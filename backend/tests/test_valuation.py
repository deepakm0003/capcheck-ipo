"""Valuation: the peer table and date tables read from the Basis for Offer Price chapter, the
multiples at both ends of the band with lineage, the live Excel sheet and the note section.
Every figure here is invented and round; the Tonbo checks run only when the RHP is present."""

import io
import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from capcheck.domain.records import Basis, Confidence, ValidationStatus
from capcheck.engine.valuation import analyse_valuation, stub_months
from capcheck.engine.working import build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.note.docx_export import build_note_docx
from capcheck.note.model import Para, Table
from capcheck.pipeline.extraction import analyse_pdf
from capcheck.policy.engine import evaluate, load_policy
from capcheck.store.repo import IPORecord
from tests.basis_pdf import basis_pdf
from tests.helpers import new_ipo, upload
from tests.test_excel import compile_book, find_row
from tests.test_note import note_for
from tests.test_working import IPO, fld, tonbo_like

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
C = Basis.CONSOLIDATED


def by_key(analysis):
    return {(r.field, r.period): r for r in analysis.results}


# --- extraction ------------------------------------------------------------------------------


def test_peer_table_is_read_cell_by_cell_with_its_page_and_quote():
    r = by_key(analyse_pdf(basis_pdf(), "rhp"))
    names = [r[(f"peer_{i:02d}_name", None)].value for i in (1, 2, 3)]
    assert names == ["Alpha Defence Systems Limited", "Beta Electronics Limited", "Gamma Microwave Limited"]
    assert r[("peer_01_name", None)].confidence is Confidence.GREEN  # printed again in the KPI comparison
    assert r[("peer_03_name", None)].confidence is Confidence.AMBER  # printed once: for a person to confirm
    assert "single location" in r[("peer_03_name", None)].checks_failed[0]
    assert r[("peer_02_basis", None)].value == "Standalone" and r[("peer_02_basis", None)].unit.value == "text"
    alpha = r[("peer_01_revenue", None)]
    assert alpha.value == Decimal("5000.00") and alpha.unit.value == "INR million"  # unit from the column heading
    assert alpha.sources[0].page == 2 and alpha.sources[0].printed == "5,000.00"
    assert "Alpha Defence Systems" in alpha.sources[0].quote and alpha.sources[0].bbox[2] > alpha.sources[0].bbox[0]
    assert r[("peer_01_face_value", None)].value == Decimal("10")
    assert r[("peer_01_nav", None)].value == Decimal("100.00")
    assert r[("peer_02_ronw", None)].value == Decimal("12.50") and r[("peer_02_ronw", None)].unit.value == "percent"
    # P/E agrees with closing price / diluted EPS, so the three cells are confirmed by arithmetic
    for i, pe in ((1, "40.00"), (2, "20.00"), (3, "30.00")):
        for cell in ("pe", "price", "eps_diluted"):
            f = r[(f"peer_{i:02d}_{cell}", None)]
            assert f.confidence is Confidence.GREEN and f.status is ValidationStatus.VERIFIED, (i, cell)
        assert r[(f"peer_{i:02d}_pe", None)].value == Decimal(pe)
    assert "identity: peer P/E = closing price / diluted EPS (Alpha Defence Systems Limited)" in \
        r[("peer_01_pe", None)].checks_passed
    # A value printed once stays AMBER: no guessing, a person confirms it
    assert r[("peer_01_eps_basic", None)].confidence is Confidence.AMBER


def test_na_cells_are_blank_and_say_so():
    r = by_key(analyse_pdf(basis_pdf(), "rhp"))
    for i in (1, 3):
        na = r[(f"peer_{i:02d}_ronw", None)]
        assert na.value is None and na.status is ValidationStatus.MISSING and na.confidence is Confidence.RED
        assert na.note == "printed as NA: not stated for this peer"
        assert na.sources[0].printed == "NA" and na.sources[0].page == 2 and na.sources[0].placeholder


def test_pe_statistics_and_weighted_averages_are_recomputed():
    r = by_key(analyse_pdf(basis_pdf(), "rhp"))
    assert r[("peer_average_pe", None)].value == Decimal("30.00")  # the sentence and the table agree
    assert r[("peer_pe_highest", None)].value == Decimal("40.00")
    assert r[("peer_pe_lowest", None)].value == Decimal("20.00")
    assert all(r[(f, None)].confidence is Confidence.GREEN for f in ("peer_average_pe", "peer_pe_highest",
                                                                      "peer_pe_lowest"))
    assert any(c.startswith("identity: peer average P/E") for c in r[("peer_average_pe", None)].checks_passed)
    # EPS and RoNW by date, with the weights the RHP prints, and the issuer's own peer row agreeing
    assert r[("eps_basic", "FY26")].value == Decimal("12.00") and r[("eps_diluted", "FY26")].value == Decimal("10.00")
    eps = r[("eps_diluted", "FY26")]  # the EPS table and the peer table's issuer row agree
    assert "agreement: 2 locations (pages 2)" in eps.checks_passed and "single location" not in str(eps.checks_failed)
    assert r[("eps_diluted", "Jun-2026")].value == Decimal("-1.50")  # the stub, not annualised
    assert r[("eps_diluted", "FY24")].value == Decimal("5.00")
    w = r[("weighted_average_eps_diluted", None)]
    assert w.value == Decimal("8.50") and w.confidence is Confidence.GREEN
    assert any("sum of each year's value x its weight" in c for c in w.checks_passed)
    assert r[("weighted_average_eps_basic", None)].value == Decimal("10.00")
    assert r[("weighted_average_ronw", None)].value == Decimal("13.00")
    assert r[("ronw_reported", "FY26")].value == Decimal("15.00")
    assert r[("ronw_reported", "Jun-2026")].value == Decimal("-2.00")
    assert r[("ronw_reported", "FY26")].confidence is Confidence.GREEN  # equals ROE in the issuer's row
    assert r[("nav_per_share", "Jun-2026")].value == Decimal("50.00")
    assert r[("nav_per_share", "FY26")].value == Decimal("48.00")
    # the issuer's row: period from "financial year ended March 31, 2026"
    assert r[("revenue_from_operations", "FY26")].value == Decimal("3626.48")
    assert r[("revenue_from_operations", "FY26")].unit.value == "INR million"
    assert r[("face_value", None)].value == Decimal("2")


def test_a_printed_pe_that_does_not_match_is_flagged_not_fixed():
    r = by_key(analyse_pdf(basis_pdf(gamma_pe="31.00"), "rhp"))
    pe = r[("peer_03_pe", None)]
    assert pe.value == Decimal("31.00")  # as printed: never corrected by code
    assert pe.confidence is Confidence.AMBER and pe.status is ValidationStatus.NEEDS_REVIEW
    assert any("computed 30.00 vs stated 31.00" in c for c in pe.checks_failed)
    avg = r[("peer_average_pe", None)]  # the stated 30.00 no longer equals the mean of the printed P/Es
    assert avg.confidence is Confidence.AMBER and any("computed 30.33 vs stated 30.00" in c for c in avg.checks_failed)
    alpha = r[("peer_01_pe", None)]  # the other peers' own P/E still agrees; only the average check names them
    assert "identity: peer P/E = closing price / diluted EPS (Alpha Defence Systems Limited)" in alpha.checks_passed
    assert [c for c in alpha.checks_failed if "closing price / diluted EPS" in c] == []


# --- engine ------------------------------------------------------------------------------------


def peer_fields(**overrides):
    rows = [
        ("Alpha Defence Systems Limited", "Consolidated", "5000.00", "10", "400.00", "40.00", "10.00", "10.00", None,
         "100.00"),
        ("Beta Electronics Limited", "Standalone", "8000.00", "1", "300.00", "20.00", "15.00", "15.00", "12.50",
         "80.00"),
        ("Gamma Microwave Limited", "Consolidated", "6000.00", "2", "150.00", "30.00", "5.00", "5.00", None, "60.00"),
    ]
    out = []
    for i, (name, basis, rev, fv, price, pe, eb, ed, ronw, nav) in enumerate(rows, start=1):
        p = f"peer_{i:02d}_"
        out += [fld(p + "name", None).model_copy(update={"value": name, "unit": "text"}),
                fld(p + "basis", None).model_copy(update={"value": basis, "unit": "text"}),
                fld(p + "revenue", rev, unit="INR million"), fld(p + "face_value", fv, unit="INR"),
                fld(p + "price", price, unit="INR"), fld(p + "pe", pe, unit="x"), fld(p + "eps_basic", eb, unit="INR"),
                fld(p + "eps_diluted", ed, unit="INR"),
                fld(p + "nav", nav, unit="INR", confidence=overrides.get("nav_confidence", Confidence.GREEN))]
        out.append(fld(p + "ronw", ronw, unit="percent") if ronw else
                   fld(p + "ronw", None, unit="percent", confidence=Confidence.RED, status=ValidationStatus.MISSING))
    return out


def valuation_fields(*extra, **overrides):
    stated = [fld("peer_average_pe", "30.00", unit="x"), fld("peer_pe_highest", "40.00", unit="x"),
              fld("peer_pe_lowest", "20.00", unit="x"),
              fld("nav_per_share", "94.01", "Jun-2026", "INR"), fld("nav_per_share", "96.57", "FY26", "INR"),
              fld("eps_diluted", "-3.20", "Jun-2026", "INR", basis=C),
              fld("ebitda_reported", "1046.18", "FY26", "INR million", basis=C),
              fld("ebitda_reported", "1390.64", "FY25", "INR million", basis=C),
              fld("cash_and_bank_balances", "161.79", "FY26", "INR million", basis=C),
              fld("pe_diluted_at_floor", "74.89", unit="x")]
    return tonbo_like(*peer_fields(**overrides), *stated, *extra)


def same(a: Decimal, b: Decimal) -> bool:
    """The engine divides at 34 digits; the test context at 28: compare to twelve places."""
    return a.quantize(Decimal("1e-12")) == b.quantize(Decimal("1e-12"))


def test_multiples_at_floor_and_cap_with_lineage():
    v = analyse_valuation(IPO, valuation_fields())
    assert v.available and v.latest_fy == "FY26" and v.stub == "Jun-2026" and v.stub_months == 3
    cap, floor = v.metric("market_cap", "cap"), v.metric("market_cap", "floor")
    assert cap.result == Decimal("4009.747") and floor.result == Decimal("3809.25965")  # shares x price, in crore
    assert cap.unit == "INR crore" and len(cap.input_record_ids) == 2
    pe = v.metric("pe", "cap")
    assert same(pe.result, Decimal(700) / Decimal("8.88")) and pe.period == "FY26" and "diluted_eps" in pe.formula
    assert same(v.metric("pe", "floor").result, Decimal(665) / Decimal("8.88"))
    pb = v.metric("pb", "cap")
    assert same(pb.result, Decimal(700) / Decimal("94.01")) and pb.period == "Jun-2026"  # the stub NAV when usable
    ev = v.metric("ev", "cap")  # market cap + long-term + short-term borrowings - cash, all in crore
    assert ev.result == Decimal("4009.747") + Decimal(0) + Decimal(30) - Decimal("16.179")
    assert same(v.metric("ev_ebitda", "cap").result, ev.result / Decimal("104.618"))
    prem = v.metric("pe_vs_peer_median", "cap")
    assert same(prem.result, (pe.result / Decimal(30) - 1) * 100) and prem.unit == "percent"
    assert same(v.metric("pe_vs_peer_average", "cap").result, (pe.result / Decimal(30) - 1) * 100)
    assert v.metric("peer_median_pe").result == Decimal(30) and v.metric("peer_mean_pe").result == Decimal(30)
    assert [p.pb.result for p in v.peers] == [Decimal(4), Decimal("3.75"), Decimal("2.5")]  # price / NAV
    assert v.metric("peer_median_pb").result == Decimal("3.75")
    assert [p.name.value for p in v.peers][1] == "Beta Electronics Limited"
    assert v.peers[0].not_stated == ["ronw"] and v.peers[0].ronw is None
    assert all(isinstance(x.result, Decimal) for pt in v.points for x in pt.metrics if x.result is not None)


def test_stub_eps_is_annualised_and_a_loss_gives_no_pe():
    v = analyse_valuation(IPO, valuation_fields())
    ann = v.metric("eps_annualised")
    assert ann.result == Decimal("-12.80") and ann.period == "Jun-2026"
    assert "× 12 ÷ 3" in ann.formula and "annualised" in ann.formula
    for point in ("floor", "cap"):
        pa = v.metric("pe_annualised", point)
        assert pa.result is None and pa.exception.startswith("P/E not meaningful")
    # a profitable stub: the P/E on the annualised EPS is a number
    v = analyse_valuation(IPO, valuation_fields(fld("eps_diluted", "2.50", "Jun-2026", "INR", basis=C)))
    assert v.metric("eps_annualised").result == Decimal("10.00")
    assert same(v.metric("pe_annualised", "cap").result, Decimal(700) / Decimal(10))
    assert stub_months("Sep-2026") == 6 and stub_months("Dec-2026") == 9 and stub_months("FY26") is None


def test_cagr_runs_over_the_same_basis_years_only():
    v = analyse_valuation(IPO, valuation_fields())
    assert v.cagr_span == "FY25-FY26"  # FY24 is standalone in the Tonbo-like figures
    rev = v.metric("revenue_cagr")
    assert rev.period == "FY25-FY26" and rev.unit == "percent"
    assert rev.result.quantize(Decimal("0.0001")) == ((Decimal("3626.48") / Decimal("3200") - 1) * 100).quantize(
        Decimal("0.0001"))
    assert v.metric("ebitda_cagr").result.quantize(Decimal("0.01")) == Decimal("-24.77")
    assert any(g.startswith("CAGR from FY24: not calculated, FY24 is on a different basis (standalone)")
               for g in v.gaps)
    # three years on one basis: the exponent is 1/2
    same = [fld("revenue_from_operations", "3200.00", "FY24", "INR million", basis=C),
            fld("pat", "600.00", "FY24", "INR million", basis=C),
            fld("ebitda_reported", "800.00", "FY24", "INR million", basis=C)]
    v = analyse_valuation(IPO, valuation_fields(*same))
    assert v.cagr_span == "FY24-FY26" and "^ (1 ÷ 2)" in v.metric("revenue_cagr").formula
    r = v.metric("revenue_cagr").result
    assert ((1 + r / 100) ** 2 * Decimal("3200.00")).quantize(Decimal("0.01")) == Decimal("3626.48")


def test_zero_or_negative_inputs_give_an_exception_not_a_number():
    v = analyse_valuation(IPO, valuation_fields(fld("ebitda_reported", "0", "FY26", "INR million", basis=C)))
    eve = v.metric("ev_ebitda", "cap")
    assert eve.result is None and "EBITDA" in eve.exception
    v = analyse_valuation(IPO, valuation_fields(fld("pat", "-10.00", "FY25", "INR million", basis=C)))
    pat = v.metric("pat_cagr")
    assert pat.result is None and pat.exception.startswith("CAGR not defined")


def test_unverified_peer_nav_leaves_price_to_book_out():
    v = analyse_valuation(IPO, valuation_fields(nav_confidence=Confidence.AMBER))
    assert all(p.pb is None for p in v.peers) and v.metric("peer_median_pb") is None
    assert any("nav" in g for g in v.gaps)
    assert v.metric("peer_median_pe").result == Decimal(30)  # the P/E side is unaffected


def test_stated_figures_are_recomputed_and_compared():
    v = analyse_valuation(IPO, valuation_fields())
    checks = {c.name: c for c in v.checks}
    assert checks["peer average P/E"].ok and checks["peer average P/E"].computed == Decimal(30)
    assert checks["highest peer P/E"].ok and checks["lowest peer P/E"].ok
    assert checks["P/E at floor price"].ok and checks["P/E at cap price"].ok
    assert checks["P/E at floor price"].stated == Decimal("74.89")
    v = analyse_valuation(IPO, valuation_fields(fld("peer_average_pe", "31.00", unit="x")))
    assert {c.name: c.ok for c in v.checks}["peer average P/E"] is False


def test_no_valuation_without_the_basis_chapter():
    v = analyse_valuation(IPO, tonbo_like())
    assert not v.peers and v.metric("peer_median_pe") is None
    assert v.metric("pe", "cap").result is not None  # the issuer's own multiples still stand


# --- Excel -------------------------------------------------------------------------------------


def workbook(fields):
    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    facts = replace(w.facts, free_float_pct=Decimal("21.25"))
    policy = load_policy()
    v = analyse_valuation(IPO, fields)
    return build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, facts, policy), facts=facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 14, tzinfo=UTC), valuation=v), v


def test_valuation_sheet_is_live_formulas_that_agree_with_the_engine(tmp_path):
    data, v = workbook(valuation_fields())
    wb, xl = compile_book(data, tmp_path)
    assert "Valuation" in wb.sheetnames
    formulas = [f"{s.title}!{c.coordinate}" for s in wb.worksheets for row in s.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    errors = [(a, val) for a in formulas if isinstance(val := xl.evaluate(a), str) and val.startswith("#")]
    assert not errors and len(formulas) > 300
    assert xl.evaluate("Reconciliation!B3") == 0  # every valuation formula agrees with the engine
    labels = [wb["Reconciliation"].cell(r, 1).value for r in range(6, wb["Reconciliation"].max_row + 1)]
    assert "pe (cap price)" in labels and "peer_median_pe" in labels and "revenue_cagr" in labels
    ws = wb["Valuation"]
    assert xl.evaluate(f"Valuation!B{find_row(ws, 'Peer median P/E')}") == 30
    r = find_row(ws, "Peer average P/E, recalculated")
    assert xl.evaluate(f"Valuation!B{r}") == 30 and xl.evaluate(f"Valuation!E{r}") == "yes"
    r = find_row(ws, "P/E on annualised Jun-2026 EPS")
    assert xl.evaluate(f"Valuation!B{r}") == "n/m: not positive"  # a loss: no number
    r = find_row(ws, "Diluted EPS Jun-2026 annualised (x 12 / months)")
    assert xl.evaluate(f"Valuation!B{r}") == pytest.approx(-12.8)
    r = find_row(ws, "1. Alpha Defence Systems Limited")
    assert ws.cell(r, 9).value == "NA in RHP" and xl.evaluate(f"Valuation!L{r}") == "yes"
    assert xl.evaluate(f"Valuation!K{r}") == pytest.approx(40)
    # the stated figures sit in blue (as printed) and the recomputed ones are black formulas
    assert ws.cell(find_row(ws, "Peer median P/E"), 2).value.startswith("=")


def test_valuation_formulas_follow_an_edit(tmp_path):
    data, _ = workbook(valuation_fields())
    wb, xl = compile_book(data, tmp_path)
    ws, sources = wb["Valuation"], wb["Sources"]
    pe_cap = f"Valuation!C{find_row(ws, 'P/E on FY26 diluted EPS')}"
    assert xl.evaluate(pe_cap) == pytest.approx(700 / 8.88)
    cap_row = next(r for r in range(5, sources.max_row + 1) if sources.cell(r, 2).value == "price_band_upper")
    xl.set_value(f"Sources!E{cap_row}", 888)
    assert xl.evaluate(pe_cap) == pytest.approx(888 / 8.88)
    prem = f"Valuation!C{find_row(ws, 'P/E premium (discount) to the peer median')}"
    assert xl.evaluate(prem) == pytest.approx(888 / 8.88 / 30 - 1)


def test_workbook_lists_valuation_exceptions_and_mismatches(tmp_path):
    data, _ = workbook(valuation_fields(fld("peer_average_pe", "31.00", unit="x")))
    wb, _ = compile_book(data, tmp_path)
    exc = [wb["Exceptions"].cell(r, 3).value for r in range(1, wb["Exceptions"].max_row + 1)]
    assert "Valuation metric not calculated" in exc and "Recomputed figure differs from document" in exc
    conflicts = " ".join(str(wb["Conflicts"].cell(r, 4).value) for r in range(1, wb["Conflicts"].max_row + 1))
    assert "valuation vs document" in conflicts


# --- the IC note -------------------------------------------------------------------------------


def test_note_valuation_section_cites_every_number():
    fields = valuation_fields()
    assert all(s.id != "valuation" for s in note_for(fields).sections)  # only when a valuation is passed
    note = _note_with(analyse_valuation(IPO, fields), fields)
    sec = next(s for s in note.sections if s.id == "valuation")
    assert sec.title == "Annexure 1: Valuation against peers"
    paras = [b for b in sec.blocks if isinstance(b, Para)]
    text = " ".join("".join(p.text if p.text else note.refs[p.ref].text for p in b.parts) for b in paras)
    assert "78.83x at the cap price and 74.89x at the floor" in text
    assert "so the cap price is at a premium of" in text  # 78.83x against a peer median of 30x
    assert "a loss in the stub period, so no P/E on the stub is meaningful" in text
    assert "CAGR from FY24: not calculated, FY24 is on a different basis (standalone)" in text
    assert "match the recalculation" in text
    for word in ("invest", "buy", "recommend", "RBI-compliant"):
        assert word not in text
    tables = [b for b in sec.blocks if isinstance(b, Table)]
    assert tables[0].columns == ["", "At the floor price", "At the cap price"]
    assert [r.label for r in tables[1].rows][:2] == ["Issuer (at the cap price)", "Alpha Defence Systems Limited"]
    for table in tables:
        for row in table.rows:
            for cell in row.cells:
                if cell is not None:
                    assert cell.ref in note.refs and note.refs[cell.ref].kind in ("FACT", "CALC")
    alpha = tables[1].rows[1]
    assert note.refs[alpha.cells[6].ref].text == "₹10.00" and alpha.cells[7] is None  # RoNW printed NA
    docx = build_note_docx(note)
    assert docx[:2] == b"PK" and len(docx) > 20000


def _note_with(v, fields):
    from capcheck.note.builder import build_note
    from capcheck.policy.engine import capacity
    from tests.test_note import DRAFT, INPUTS
    w = build_working(IPO, fields)
    policy = load_policy()
    facts = replace(w.facts, **{k: (val if k in ("rating", "rating_outlook") else Decimal(val))
                                for k, val in INPUTS.items()})
    return build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, facts, policy), policy=policy, capacity=capacity(IPO, facts, policy),
                      inputs=INPUTS, inputs_by="maker.1", inputs_version=1, documents=[], approval=DRAFT,
                      generated_by="maker.1", generated_at=datetime.now(UTC), valuation=v)


def test_note_financial_rows_include_the_new_fields():
    fields = valuation_fields(fld("other_equity", "5417.03", "FY26", "INR million", basis=C),
                              fld("roce_reported", "11.20", "FY26", "percent", basis=C),
                              fld("ebitda_margin_reported", "28.85", "FY26", "percent", basis=C))
    note = _note_with(analyse_valuation(IPO, fields), fields)
    fin = next(s for s in note.sections if s.id == "financials")
    labels = [r.label for r in fin.blocks[0].rows]
    for label in ("EBITDA margin, as reported (%)", "NAV per share (₹)", "Other equity (₹ mn)",
                  "ROCE, as reported (%)"):
        assert label in labels, labels


# --- API -----------------------------------------------------------------------------------------


def test_valuation_endpoint_and_exports(env):
    client, repo, _, _ = env
    ipo_id = new_ipo(client)
    doc = upload(client, ipo_id, basis_pdf(), name="Synthetic_RHP.pdf").json()
    job = client.post(f"/api/documents/{doc['id']}/extract").json()
    assert job["status"] == "done", job["error"]
    fields = client.get(f"/api/ipos/{ipo_id}/fields").json()["fields"]
    by = {(f["field"], f["period"]): f for f in fields}
    assert by[("peer_01_name", None)]["value"] == "Alpha Defence Systems Limited"
    assert by[("peer_01_name", None)]["unit"] == "text" and by[("peer_01_pe", None)]["value"] == "40.00"
    assert by[("peer_01_ronw", None)]["value"] is None and "printed as NA" in by[("peer_01_ronw", None)]["note"]
    v = client.get(f"/api/ipos/{ipo_id}/valuation").json()
    assert [p["name"]["value"] for p in v["peers"]] == ["Alpha Defence Systems Limited", "Beta Electronics Limited",
                                                        "Gamma Microwave Limited"]
    assert v["peers"][0]["not_stated"] == ["ronw"] and v["peers"][0]["pe"]["value"] == "40.00"
    median = next(m for m in v["metrics"] if m["metric"] == "peer_median_pe")
    assert Decimal(median["result"]) == 30
    assert all(m["result"] is None for pt in v["points"] for m in pt["metrics"])  # no price band yet: [●]
    # the price band and the issuer's figures arrive (here: seeded as verified fields)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like()], reason="test seed")
    v = client.get(f"/api/ipos/{ipo_id}/valuation").json()
    cap = next(pt for pt in v["points"] if pt["point"] == "cap")
    pe = next(m for m in cap["metrics"] if m["metric"] == "pe")
    assert Decimal(pe["result"]).quantize(Decimal("0.01")) == Decimal("78.83")
    assert client.get(f"/api/ipos/{uuid4()}/valuation").status_code == 404
    xlsx = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx")
    assert xlsx.status_code == 200
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(xlsx.content))
    assert "Valuation" in wb.sheetnames
    note = client.get(f"/api/ipos/{ipo_id}/note").json()
    assert any(s["id"] == "valuation" for s in note["sections"])


# --- the real RHP ---------------------------------------------------------------------------------


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_tonbo_basis_for_offer_price():
    with open(RHP_PATH, "rb") as fh:
        r = by_key(analyse_pdf(fh.read(), "rhp"))
    names = [r[(f"peer_{i:02d}_name", None)].value for i in range(1, 6)]
    assert names == ["Paras Defence and Space Technologies Limited", "Data Patterns (India) Limited",
                     "Astra Microwave Products Limited", "Zen Technologies Limited", "Bharat Electronics Limited"]
    assert all(r[(f"peer_{i:02d}_name", None)].confidence is Confidence.GREEN for i in range(1, 6))
    assert r[("peer_01_pe", None)].value == Decimal("117.74") and r[("peer_01_pe", None)].confidence is Confidence.GREEN
    assert r[("peer_05_pe", None)].value == Decimal("45.70") and r[("peer_05_price", None)].value == Decimal("378.85")
    assert r[("peer_average_pe", None)].value == Decimal("81.62")
    assert r[("peer_pe_highest", None)].value == Decimal("117.74")
    assert r[("peer_pe_lowest", None)].value == Decimal("45.70")
    assert r[("nav_per_share", "Jun-2026")].value == Decimal("94.01")
    assert r[("nav_per_share", "Jun-2026")].confidence is Confidence.GREEN  # total equity / shares agrees
    assert r[("weighted_average_eps_diluted", None)].value == Decimal("10.95")
    assert r[("weighted_average_ronw", None)].value == Decimal("20.40")
    assert r[("ronw_reported", "Jun-2026")].value == Decimal("-3.25")
    assert r[("other_equity", "FY26")].confidence is Confidence.GREEN
    assert r[("ebitda_margin_reported", "FY26")].confidence is Confidence.GREEN
    roce = r[("roce_reported", "FY26")]  # printed again in another chapter
    assert roce.confidence is Confidence.GREEN and any("another page" in c for c in roce.checks_passed)
    na = [f for (f, p), x in r.items() if f.startswith("peer_") and x.status is ValidationStatus.MISSING]
    assert sorted(na) == ["peer_01_ronw", "peer_03_ronw", "peer_04_ronw", "peer_05_ronw"]


def test_forward_price_to_book_the_banks_way(tmp_path):
    """Market cap / (total equity + fresh issue proceeds + the analyst's expected PAT). An offer
    for sale raises nothing for the company, so the fresh issue adds zero."""
    fields = valuation_fields(fld("total_equity", "5385.37", "Jun-2026", "INR million", basis=C),
                              fld("issued_capital_shares", "57282100", unit="count"))
    v = analyse_valuation(IPO, fields, expected_pat_next_fy_crore=Decimal("50"))
    book, pb = v.metric("forward_book", "cap"), v.metric("pb_forward", "cap")
    assert book.period == "Jun-2026" and same(book.result, Decimal("538.537") + 50)
    assert book.inputs["fresh_issue_shares"] == 0
    assert same(pb.result, Decimal("4009.747") / (Decimal("538.537") + 50))
    assert same(v.metric("pb_forward", "floor").result, Decimal("3809.25965") / (Decimal("538.537") + 50))
    # without the analyst's figure there is no forward multiple, and the gap says why
    bare = analyse_valuation(IPO, fields)
    assert bare.metric("pb_forward", "cap") is None
    assert any("expected PAT" in g for g in bare.gaps)

    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    policy = load_policy()
    data = build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, w.facts, policy), facts=w.facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 16, tzinfo=UTC), valuation=v)
    wb, xl = compile_book(data, tmp_path)
    assert xl.evaluate("Reconciliation!B3") == 0  # the sheet's formulas agree with the engine
    ws = wb["Valuation"]
    r = find_row(ws, "Price to forward book")
    assert xl.evaluate(f"Valuation!C{r}") == pytest.approx(float(pb.result))
    labels = [wb["Reconciliation"].cell(i, 1).value for i in range(6, wb["Reconciliation"].max_row + 1)]
    assert "pb_forward (cap price)" in labels


def test_basis_table_cells_are_labelled_by_column_heading_and_row():
    """The AI label check judges a value by its label. In the Basis chapter's tables the column
    heading says what a figure is and the row only names a date or a company, so the label must
    carry both, and never the figures on the row."""
    r = by_key(analyse_pdf(basis_pdf(), "rhp"))
    labels = {s.label for s in r[("eps_basic", "FY26")].sources}
    assert any(lbl.startswith("Basic EPS") and lbl.endswith("(row: March 31, 2026)") for lbl in labels), labels
    assert any("EPS Basic" in lbl and "(row: Our Company" in lbl for lbl in labels), labels
    assert not any("12.00" in lbl for lbl in labels)  # the row's figures stay out of the label
    revenue = r[("revenue_from_operations", "FY26")].sources[0].label
    assert revenue.startswith("Revenue from operations") and "(row: Our Company" in revenue
    peer = r[("peer_01_revenue", None)].sources[0].label
    assert peer.startswith("Revenue from operations") and peer.endswith("(row: Alpha Defence Systems Limited)")
