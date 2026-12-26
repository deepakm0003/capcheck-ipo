"""Anchor book: the allocation letter's rows and totals, the NSE post-anchor split, the
cross-document agreement check, the engine, the Excel sheet, the note section and the API."""

import io
import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import openpyxl
import pytest
from docx import Document

from capcheck.domain.dates import DateParseError, long_date, parse_date
from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.engine.anchor import analyse_anchor
from capcheck.engine.working import build_working
from capcheck.evaluation.score import load_key, main
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.extract.candidates import load_specs
from capcheck.extract.verify import to_records
from capcheck.note.builder import build_note
from capcheck.note.docx_export import build_note_docx
from capcheck.note.model import Para, Table
from capcheck.pipeline.extraction import analyse_pdf, cross_check_documents
from capcheck.policy.engine import capacity, evaluate, load_policy
from capcheck.store.repo import DocumentRecord, InMemoryRepository, IPORecord
from tests.anchor_pdf import INVESTORS, letter_pdf, nse_pdf
from tests.helpers import new_ipo, upload
from tests.test_excel import compile_book
from tests.test_working import IPO, fld, tonbo_like

PUBLIC = "../../data_pack/public"
LETTER_PATH = os.environ.get("CAPCHECK_TONBO_ANCHOR_LETTER", f"{PUBLIC}/Anchor_Intimation_Letter.pdf")
PARAMS_PATH = os.environ.get("CAPCHECK_TONBO_POST_ANCHOR", f"{PUBLIC}/POSTANCHOR_PARAMETERS_TONBO.pdf")
ISSUE_INFO_PATH = os.environ.get("CAPCHECK_TONBO_ISSUE_INFO", f"{PUBLIC}/Issue_Information_NSE_India.pdf")
KEYS = "eval/answer_keys"
RHP_OFFER = [fld("qib_portion_pct", "50", unit="percent"), fld("anchor_portion_pct_of_qib", "60", unit="percent"),
             fld("nii_portion_pct", "15", unit="percent"), fld("retail_portion_pct", "35", unit="percent")]


# --- dates --------------------------------------------------------------------------------

@pytest.mark.parametrize(("token", "iso"), [
    ("October 14, 2026", "2026-10-14"), ("Wednesday, October 14, 2026", "2026-10-14"),
    ("15-Oct-2026", "2026-10-15"), ("15 October 2026", "2026-10-15"), ("1st March, 2026", "2026-03-01"),
    ("Oct. 15, 2026", "2026-10-15"),
])
def test_parse_date(token, iso):
    assert parse_date(token) == iso


@pytest.mark.parametrize("token", ["October 2026", "10/14/2026", "Octember 14, 2026", "February 30, 2026", ""])
def test_unparseable_dates_raise(token):
    with pytest.raises(DateParseError):
        parse_date(token)


def test_long_date():
    assert long_date("2026-10-14") == "14 October 2026"


# --- the letter ---------------------------------------------------------------------------

def analyse_letter(**kwargs):
    analysis = analyse_pdf(letter_pdf(**kwargs), "anchor_letter")
    return analysis, {r.field: r for r in analysis.results}


def test_letter_rows_read_across_pages_with_repeated_headers():
    analysis, r = analyse_letter()
    tables = {t.kind: t for t in analysis.anchor_tables}
    assert tables["anchor"].pages == [1, 2] and [row.serial for row in tables["anchor"].rows] == [1, 2, 3, 4, 5]
    assert [row.name for row in tables["mutual_fund"].rows] == [INVESTORS[0][1][0], INVESTORS[1][1][0]]
    assert len(tables["life_insurer"].rows) == 1
    # Every cell of every row is cited to its page and box, and the arithmetic confirms it.
    for serial, names, shares, pct in INVESTORS:
        page = 1 if serial <= 3 else 2
        row = {cell: r[f"anchor_investor_{serial:03d}_{cell}"] for cell in ("name", "shares", "pct", "price", "amount")}
        assert row["name"].value == " ".join(names)  # a wrapped name is joined
        assert row["shares"].value == Decimal(shares.replace(",", "")) and row["pct"].value == Decimal(pct[:-1])
        assert row["amount"].value == row["shares"].value * Decimal("700.00")
        for cell, res in row.items():
            assert res.sources[0].page == page and res.sources[0].bbox is not None and res.sources[0].quote
            if cell != "name":
                assert res.confidence is Confidence.GREEN, (cell, res.checks_failed)
        assert "identity: amount = shares x allocation price" in row["shares"].checks_passed
        assert "identity: share of the anchor book = shares / total shares x 100" in row["pct"].checks_passed
    # Names printed twice are GREEN; a name printed once is GREEN because every row's figures
    # check and the whole table adds up to its TOTAL.
    assert {r[f"anchor_investor_{s:03d}_name"].confidence for s in (1, 2, 3, 4, 5)} == {Confidence.GREEN}
    assert "in a table that adds up to its TOTAL" in r["anchor_investor_004_name"].checks_passed[-1]
    # The letter's own figures: date, price, total, and the sub-table totals.
    date, price = r["anchor_allocation_date"], r["anchor_allocation_price"]
    assert date.value == "2026-10-14" and date.confidence is Confidence.GREEN
    assert price.value == Decimal("700.00") and price.confidence is Confidence.GREEN
    assert r["anchor_shares_allocated"].value == Decimal(300000) and len(r["anchor_shares_allocated"].sources) == 3
    assert r["anchor_total_amount"].value == Decimal("210000000.00")
    assert "identity: total amount = shares allocated x allocation price" in r["anchor_total_amount"].checks_passed
    assert r["anchor_mf_shares"].value == Decimal(160000) and r["anchor_mf_pct"].value == Decimal("53.33")
    assert r["anchor_mf_schemes"].value == 2 and r["anchor_mf_schemes"].confidence is Confidence.GREEN
    assert r["anchor_mf_amount"].value == Decimal("112000000.00")
    assert r["anchor_mf_amount"].confidence is Confidence.GREEN
    assert r["anchor_insurer_shares"].value == Decimal(50000) and r["anchor_insurer_schemes"].value == 1
    assert r["anchor_mf_count"].confidence is Confidence.AMBER  # fund houses cannot be recounted from schemes
    assert not [x for x in analysis.results if x.confidence is Confidence.RED]


def test_categories_come_only_from_the_sub_tables():
    _, r = analyse_letter()
    cats = {s: r[f"anchor_investor_{s:03d}_category"] for s in range(1, 6)}
    assert [c.value for c in cats.values()] == ["domestic_mutual_fund", "domestic_mutual_fund", "life_insurer",
                                                "unclassified", "unclassified"]
    assert cats[1].confidence is Confidence.GREEN and cats[1].sources[0].page == 2
    assert "Mutual Fund scheme" in cats[1].checks_passed[0]
    # "GAMMA GLOBAL FUNDS" is not inferred foreign, "DELTA INVESTMENTS" not inferred anything: nothing is guessed.
    # Every table adds up, so the letter leaving the investor out is itself a verified fact.
    assert cats[4].confidence is Confidence.GREEN and cats[4].value == "unclassified"
    assert "nothing is inferred from the name" in cats[4].checks_passed[0]


def test_a_table_that_does_not_add_up_settles_no_name_and_no_category():
    from capcheck.extract.anchor import apply_row_checks, category_results
    analysis, r = analyse_letter()
    main_t = next(t for t in analysis.anchor_tables if t.kind == "anchor")
    sub = next(t for t in analysis.anchor_tables if t.kind == "mutual_fund")
    short = replace(main_t, rows=main_t.rows[:-1])  # the last row was not read
    name = r["anchor_investor_004_name"]
    name.confidence, name.checks_failed = Confidence.AMBER, ["agreement: single location only"]
    apply_row_checks([name], [short])
    assert name.confidence is Confidence.AMBER
    cat = next(c for c in category_results([short, sub]) if c.field == "anchor_investor_004_category")
    assert cat.confidence is Confidence.AMBER and cat.status is ValidationStatus.NEEDS_REVIEW


def test_a_name_wrapped_inside_a_token_still_matches_its_sub_table_row():
    from capcheck.extract.anchor import AnchorRow, AnchorTable, category_results
    from capcheck.extract.candidates import compact_key
    assert compact_key("FUND(ULIF018/PENSPRESER10 4)") == compact_key("Fund (ULIF018/PENSPRESER104)")
    assert compact_key("ALPHA FUND") != compact_key("ALPHA FUNDS")
    box = (0.0, 0.0, 1.0, 1.0)
    main_t = AnchorTable("anchor", [1], [AnchorRow("anchor", 1, 1, "AXIS LIFE PENSION FUND(ULIF018 PENSPRESER10 4)",
                                                   box, "")])
    sub = AnchorTable("life_insurer", [2], [AnchorRow("life_insurer", 1, 2, "AXIS LIFE PENSION FUND(ULIF018 "
                                                      "PENSPRESER104)", box, "")])
    (cat,) = category_results([main_t, sub])
    assert cat.value == "life_insurer" and cat.confidence is Confidence.GREEN


def test_a_row_whose_amount_is_wrong_is_never_green():
    _, r = analyse_letter(wrong_amount_row=5)
    for cell in ("shares", "price", "amount"):
        res = r[f"anchor_investor_005_{cell}"]
        assert res.confidence is Confidence.AMBER and res.status is ValidationStatus.NEEDS_REVIEW
        assert any(f.startswith("identity: amount = shares x allocation price") for f in res.checks_failed)
    assert r["anchor_investor_005_pct"].confidence is Confidence.GREEN  # the share of the book still agrees
    # The amounts no longer add to the printed TOTAL either, so every amount in the table is held for a person.
    assert r["anchor_investor_004_shares"].confidence is Confidence.GREEN
    assert r["anchor_investor_004_amount"].confidence is Confidence.AMBER
    failed = r["anchor_investor_004_amount"].checks_failed
    assert "table: rows sum to 210000001.00, not the printed TOTAL 210000000.00" in failed
    assert r["anchor_total_amount"].confidence is Confidence.AMBER


def test_nse_post_anchor_split_is_confirmed_by_its_own_identities():
    analysis = analyse_pdf(nse_pdf(), "nse_post_anchor")
    r = {x.field: x for x in analysis.results}
    assert r["offer_open_date"].value == "2026-10-15" and r["offer_close_date"].value == "2026-10-19"
    assert r["offer_close_date"].confidence is Confidence.GREEN  # issue period and closure time agree
    assert r["price_band_upper"].value == Decimal(700) and r["price_band_upper"].confidence is Confidence.GREEN
    assert r["price_band_lower"].confidence is Confidence.AMBER  # printed once
    split = {k: r[k].value for k in ("qib_shares_net_of_anchor", "nii_shares", "nii_big_shares", "nii_small_shares",
                                      "retail_shares", "total_issue_shares_ex_anchor", "anchor_shares_allocated",
                                      "offer_for_sale_shares", "employee_reservation_shares")}
    assert split["total_issue_shares_ex_anchor"] == Decimal(11874046) and split["nii_shares"] == Decimal(1824007)
    assert split["qib_shares_net_of_anchor"] == Decimal(5780022) and split["anchor_shares_allocated"] == Decimal(300000)
    for name in split:  # each printed once, confirmed by the sheet's own sums
        assert r[name].confidence is Confidence.GREEN, (name, r[name].checks_failed)
    assert any(c.startswith("identity") for c in r["retail_shares"].checks_passed)
    assert not [x for x in analysis.results if x.confidence is Confidence.RED]


# --- a second document as a second source ------------------------------------------------

def _repo_with_ipo():
    repo = InMemoryRepository()
    ipo = repo.create_ipo(IPORecord(issuer_name="Example Imaging Limited", board="mainboard", created_by="maker.1"))
    return repo, ipo.id


def _doc(repo, ipo_id, name, sha):
    return repo.add_document(DocumentRecord(ipo_id=ipo_id, file_name=name, doc_type="nse_post_anchor",
                                            confidentiality="public", sha256=sha, size_bytes=10, page_count=1,
                                            original_key="k", sanitised_key=None, uploaded_by="maker.1"))


def _rec(ipo_id, doc, field, value, unit, confidence=Confidence.AMBER, created_by="system"):
    single = confidence is Confidence.AMBER
    return ExtractedField(ipo_id=ipo_id, field=field, value=value, unit=unit, confidence=confidence,
                          status=ValidationStatus.NEEDS_REVIEW if single else ValidationStatus.VERIFIED,
                          checks_failed=("agreement: single location only",) if single else (), created_by=created_by,
                          source=SourceRef(document_id=doc.id, file_name=doc.file_name, page=1, quote="x 1"))


def test_cross_check_documents_confirms_or_conflicts():
    repo, ipo_id = _repo_with_ipo()
    rhp, nse = _doc(repo, ipo_id, "RHP.pdf", "a" * 64), _doc(repo, ipo_id, "NSE.pdf", "b" * 64)
    repo.add_fields([_rec(ipo_id, rhp, "face_value", Decimal(2), "INR", Confidence.GREEN),
                     _rec(ipo_id, rhp, "min_bid_lot", Decimal(21), "count", Confidence.GREEN),
                     _rec(ipo_id, rhp, "offer_open_date", "2026-10-15", "date")], reason="seed")
    new = [_rec(ipo_id, nse, "face_value", Decimal("2.00"), "INR"),  # same value, written differently
           _rec(ipo_id, nse, "min_bid_lot", Decimal(20), "count"),  # disagrees
           _rec(ipo_id, nse, "offer_open_date", "2026-10-15", "date"),  # text values compare too
           _rec(ipo_id, nse, "employee_discount", Decimal(65), "INR")]  # nothing to compare with
    out = {f.field: f for f in cross_check_documents(repo, ipo_id, new)}
    assert out["face_value"].confidence is Confidence.GREEN and out["face_value"].checks_failed == ()
    assert out["face_value"].checks_passed == ("agreement: matches RHP.pdf p1",)
    assert out["offer_open_date"].confidence is Confidence.GREEN
    lot = out["min_bid_lot"]
    assert lot.value is None and lot.confidence is Confidence.RED and lot.status is ValidationStatus.CONFLICT
    assert "agreement: sources disagree (RHP.pdf p1: 21 count; NSE.pdf p1: 20 count)" in lot.checks_failed
    assert out["employee_discount"].confidence is Confidence.AMBER
    # The same document read again, or a value a person already confirmed, is not a second source.
    again = cross_check_documents(repo, ipo_id, [_rec(ipo_id, rhp, "min_bid_lot", Decimal(22), "count")])
    assert again[0].value == Decimal(22) and again[0].confidence is Confidence.AMBER and again[0].checks_passed == ()
    repo.add_fields([_rec(ipo_id, rhp, "face_value", Decimal(2), "INR", Confidence.GREEN, created_by="checker.1")],
                    reason="confirmed")
    # A different document disagreeing with a value a person confirmed reopens it as a conflict,
    # the person's value one of the readings; it never replaces it.
    kept = cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, "face_value", Decimal(3), "INR")])
    assert kept[0].value is None and kept[0].status is ValidationStatus.CONFLICT
    assert any(x.value == Decimal(2) and "confirmed by checker.1" in x.authority for x in kept[0].readings)
    assert cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, "face_value", Decimal(2), "INR")]) == []


# --- the engine ---------------------------------------------------------------------------

def tfld(name, text, *, unit="text", confidence=Confidence.GREEN):
    status = ValidationStatus.VERIFIED if confidence is Confidence.GREEN else ValidationStatus.NEEDS_REVIEW
    return ExtractedField(ipo_id=IPO, field=name, value=text, unit=unit, confidence=confidence, status=status)


def letter_fields(*, with_rhp=True, with_nse=True):
    """Field records as the synthetic letter extracts (row 5's name unconfirmed), with the RHP's
    offer structure and the NSE split."""
    rows = []
    for serial, names, shares, pct in INVESTORS:
        p = f"anchor_investor_{serial:03d}"
        n = int(shares.replace(",", ""))
        cat = "domestic_mutual_fund" if serial <= 2 else "life_insurer" if serial == 3 else "unclassified"
        rows += [tfld(f"{p}_name", " ".join(names), confidence=Confidence.AMBER if serial == 5 else Confidence.GREEN),
                 tfld(f"{p}_category", cat, confidence=Confidence.GREEN if serial <= 3 else Confidence.AMBER),
                 fld(f"{p}_shares", str(n), unit="count"), fld(f"{p}_pct", pct[:-1], unit="percent"),
                 fld(f"{p}_price", "700.00", unit="INR"), fld(f"{p}_amount", str(n * 700), unit="INR")]
    summary = [tfld("anchor_allocation_date", "2026-10-14", unit="date"),
               fld("anchor_allocation_price", "700.00", unit="INR"),
               fld("anchor_shares_allocated", "300000", unit="count"),
               fld("anchor_total_amount", "210000000.00", unit="INR"), fld("anchor_mf_shares", "160000", unit="count"),
               fld("anchor_mf_pct", "53.33", unit="percent"), fld("anchor_mf_schemes", "2", unit="count"),
               fld("anchor_insurer_shares", "50000", unit="count"), fld("anchor_insurer_pct", "16.67", unit="percent"),
               fld("anchor_insurer_schemes", "1", unit="count")]
    nse = [fld("qib_shares_net_of_anchor", "5780022", unit="count"), fld("nii_shares", "1824007", unit="count"),
           fld("retail_shares", "4256017", unit="count"), fld("total_issue_shares_ex_anchor", "11874046", unit="count")]
    return [*rows, *summary, *(RHP_OFFER if with_rhp else []), *(nse if with_nse else [])]


def metric(an, name, period=None):
    return next(m for m in an.metrics if m.metric == name and m.period == period)


def test_engine_recomputes_the_book_and_its_split_with_lineage():
    fields = [*tonbo_like(), *letter_fields()]
    an = analyse_anchor(IPO, fields)
    assert an.available and an.allocation_date.value == "2026-10-14"
    assert metric(an, "anchor_book_shares").result == Decimal(300000)
    assert len(metric(an, "anchor_book_shares").input_record_ids) == 5  # one per row
    assert metric(an, "anchor_book_crore").result == Decimal("21")
    assert metric(an, "anchor_investor_count").result == 5
    assert metric(an, "anchor_top5_pct").result == Decimal(100) and not [m for m in an.metrics if "top10" in m.metric]
    assert metric(an, "anchor_share_pct", "row 1").result.quantize(Decimal("0.01")) == Decimal("33.33")
    split = {c.category: c for c in an.category_split}
    assert split["domestic_mutual_fund"].investors == 2 and split["domestic_mutual_fund"].shares.result == 160000
    assert split["life_insurer"].pct.result.quantize(Decimal("0.01")) == Decimal("16.67")
    assert split["unclassified"].investors == 2 and split["unclassified"].shares.result == 90000
    assert an.classification_rules["unclassified"].startswith("listed in neither sub-table")
    # Offer structure: the anchor book sits inside the RHP's anchor portion, the NSE split inside the RHP's shares.
    assert metric(an, "net_offer_shares").result == Decimal(12160046)
    assert metric(an, "anchor_allowed_shares").result == Decimal("3648013.8")
    checks = {c.name: c for c in an.checks}
    assert all(c.ok for c in checks.values()), [c.name for c in checks.values() if not c.ok]
    assert checks["anchor book (shares): rows vs the letter's total"].stated == Decimal(300000)
    assert checks["anchor allocation within the anchor portion the RHP allows"].relation == "<="
    assert checks["Non-institutional portion vs the RHP's share of the net offer"].relation == ">="
    assert an.gaps == []
    inv5 = next(i for i in an.investors if i.serial == 5)
    assert inv5.usable and inv5.name.confidence == "AMBER" and inv5.category.value == "unclassified"


def test_engine_leaves_unverified_rows_out_and_flags_a_total_that_differs():
    amber = fld("anchor_investor_002_shares", "60000", unit="count", confidence=Confidence.AMBER,
                status=ValidationStatus.NEEDS_REVIEW)
    fields = [f for f in letter_fields(with_rhp=False, with_nse=False) if f.field != "anchor_investor_002_shares"]
    an = analyse_anchor(IPO, [*fields, amber])
    assert metric(an, "anchor_book_shares").result == Decimal(240000)
    assert "anchor investor 2: shares not verified, left out of the sums" in an.gaps
    assert "RHP offer size and employee reservation not verified: offer-structure checks skipped" in an.gaps
    bad = {c.name: c for c in an.checks if c.ok is False}
    assert "anchor book (shares): rows vs the letter's total" in bad
    assert bad["anchor book (shares): rows vs the letter's total"].note.endswith("differs by -60000")
    assert not next(i for i in an.investors if i.serial == 2).usable
    assert not analyse_anchor(IPO, tonbo_like()).available


# --- Excel --------------------------------------------------------------------------------

def anchor_workbook(fields):
    ipo = IPORecord(issuer_name="Example Imaging Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    policy = load_policy()
    an = analyse_anchor(IPO, fields)
    return build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, w.facts, policy), facts=w.facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 14, tzinfo=UTC), anchor=an), an


def test_anchor_sheet_formulas_reproduce_the_engine_and_stay_live(tmp_path):
    fields = [*tonbo_like(), *letter_fields()]
    data, an = anchor_workbook(fields)
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Anchor book"]
    formulas = [c.coordinate for row in ws.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert len(formulas) > 40
    values = {a: xl.evaluate(f"'Anchor book'!{a}") for a in formulas}
    assert not [a for a, v in values.items() if isinstance(v, str) and v.startswith("#")]
    first = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == 1)  # first investor row
    labels = {ws.cell(r, 2).value: r for r in range(1, first) if ws.cell(r, 2).value}
    agrees = [values[f"F{r}"] for r in labels.values() if f"F{r}" in values]
    assert agrees and set(agrees) == {"yes"}  # every engine value is reproduced by a formula
    assert values[f"D{labels['Anchor book (shares): sum of the rows']}"] == 300000
    assert values[f"D{labels['Anchor book (INR crore): shares x price / 1,00,00,000']}"] == 21
    assert values[f"D{labels['Five largest allocations (shares)']}"] == 300000
    assert values[f"D{labels['Domestic mutual fund schemes, share of the book']}"] == pytest.approx(160000 / 300000)
    agrees_total = labels["Agrees with the letter's total?"]
    assert values[f"D{agrees_total}"] == "yes"
    within = labels["Anchor allocation within the RHP's anchor portion?"]
    assert values[f"D{within}"] == "yes"
    assert ws.cell(first, 2).value == INVESTORS[0][1][0] and ws.cell(first, 3).value == "domestic_mutual_fund"
    assert ws.cell(first + 4, 12).value == "AMBER"  # row 5's name awaits a person
    assert [values[f"G{first + i}"] for i in range(5)] == ["yes"] * 5 and values[f"K{first}"] == "yes"
    # Live: change row 1's shares in Sources and the book, the ranking and the category sums follow.
    sources = wb["Sources"]
    src_row = next(r for r in range(5, sources.max_row + 1) if sources.cell(r, 2).value == "anchor_investor_001_shares")
    xl.set_value(f"Sources!E{src_row}", 100001)
    assert xl.evaluate(f"'Anchor book'!D{labels['Anchor book (shares): sum of the rows']}") == 300001
    assert xl.evaluate(f"'Anchor book'!D{labels['Domestic mutual fund schemes (shares)']}") == 160001
    assert xl.evaluate(f"'Anchor book'!D{agrees_total}") == "NO"


def test_anchor_sheet_without_a_letter_says_so_and_lists_failed_checks_as_conflicts(tmp_path):
    data, _ = anchor_workbook(tonbo_like())
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb["Anchor book"]["B4"].value == "No anchor allocation letter has been read for this IPO."
    fields = [f for f in letter_fields() if f.field != "anchor_shares_allocated"]
    data, an = anchor_workbook([*tonbo_like(), *fields, fld("anchor_shares_allocated", "300001", unit="count")])
    wb = openpyxl.load_workbook(io.BytesIO(data))
    text = " ".join(str(c.value) for row in wb["Conflicts"].iter_rows() for c in row if c.value)
    assert "anchor book (shares): rows vs the letter's total" in text and "300001" in text


# --- the note -----------------------------------------------------------------------------

DRAFT = SimpleNamespace(state="draft", label="Draft: not submitted for approval", current_sha256="ab" * 32,
                        submission=None, decision=None)


def note_with_anchor(fields):
    w = build_working(IPO, fields)
    policy = load_policy()
    facts = replace(w.facts, free_float_pct=Decimal("35"))
    return build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, facts, policy), policy=policy, capacity=capacity(IPO, facts, policy),
                      inputs={"free_float_pct": "35"}, inputs_by="maker.1", inputs_version=1, documents=[],
                      approval=DRAFT, generated_by="maker.1", generated_at=datetime.now(UTC),
                      anchor=analyse_anchor(IPO, fields))


def text_of(note, para):
    return "".join(p.text if p.text else note.refs[p.ref].text for p in para.parts)


def test_note_anchor_section_cites_every_number():
    fields = [*tonbo_like(), *letter_fields()]
    note = note_with_anchor(fields)
    section = next(s for s in note.sections if s.id == "anchor")
    order = [s.id for s in note.sections]
    assert order[order.index("offer"):][:3] == ["offer", "assessment", "anchor"]
    paras = [b for b in section.blocks if isinstance(b, Para)]
    text = " ".join(text_of(note, p) for p in paras)
    assert ("The anchor allocation letter dated 14 October 2026 records allocations to 5 investors: "
            "3,00,000 shares at ₹700.00 per share, an anchor book of ₹21.00 crore.") in text
    assert "The five largest allocations take 100.00% of the anchor book" in text
    assert "domestic mutual fund schemes took 53.33% of the book through 2 schemes, life insurers 16.67%" in text
    assert "within the anchor portion the RHP allows, 36,48,013.8 shares" in text
    for para in paras:  # no number is typed: each comes from a FACT or CALC reference
        for part in para.parts:
            if part.text:
                assert not any(ch.isdigit() for ch in part.text), part.text
            else:
                assert note.refs[part.ref].kind in {"FACT", "CALC"}
    table = next(b for b in section.blocks if isinstance(b, Table))
    assert len(table.rows) == 5 and table.columns[1] == "Anchor investor"
    row5 = table.rows[4]
    assert note.refs[row5.cells[0].ref].text == "DELTA INVESTMENTS PTE. LTD."
    assert note.refs[row5.cells[1].ref].text == "unclassified"
    assert note.refs[row5.cells[2].ref].field == "anchor_investor_005_shares"
    docx = Document(io.BytesIO(build_note_docx(note)))
    body = "\n".join(p.text for p in docx.paragraphs)
    assert "Anchor book" in body and "an anchor book of ₹21.00 crore" in body
    assert any("DELTA INVESTMENTS PTE. LTD." in c.text for t in docx.tables for row in t.rows for c in row.cells)


def test_note_flags_a_letter_figure_the_rows_do_not_reproduce():
    fields = [f for f in letter_fields() if f.field != "anchor_mf_shares"]
    note = note_with_anchor([*tonbo_like(), *fields, fld("anchor_mf_shares", "160001", unit="count")])
    section = next(s for s in note.sections if s.id == "anchor")
    flagged = [text_of(note, p) for p in section.blocks if isinstance(p, Para) and p.tone == "flag"]
    assert flagged == ["Domestic mutual fund schemes: shares in the sub-table rows vs the letter's figure: the letter "
                       "prints 1,60,001 shares where the rows give 1,60,000 shares. Listed in the conflict register."]
    assert "anchor" not in [s.id for s in note_with_anchor(tonbo_like()).sections]


# --- the API ------------------------------------------------------------------------------

def test_api_reads_the_letter_and_the_nse_sheet_and_cross_checks_them(env):
    client, repo, _, _ = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like(*RHP_OFFER)], reason="seed")
    assert client.get(f"/api/ipos/{ipo_id}/anchor").json()["available"] is False

    letter = upload(client, ipo_id, letter_pdf(), name="Anchor letter.pdf", doc_type="anchor_letter").json()
    job = client.post(f"/api/documents/{letter['id']}/extract").json()
    assert job["status"] == "done", job.get("error")
    an = client.get(f"/api/ipos/{ipo_id}/anchor").json()
    assert an["available"] and [i["serial"] for i in an["investors"]] == [1, 2, 3, 4, 5]
    assert Decimal(next(m for m in an["metrics"] if m["metric"] == "anchor_book_crore")["result"]) == Decimal("21")
    assert {c["name"]: c["ok"] for c in an["checks"]}["anchor allocation within the anchor portion the RHP allows"]
    assert any("NSE post-anchor split not read" in g for g in an["gaps"])

    nse = upload(client, ipo_id, nse_pdf(), name="Post anchor parameters.pdf", doc_type="nse_post_anchor").json()
    assert client.post(f"/api/documents/{nse['id']}/extract").json()["status"] == "done"
    an = client.get(f"/api/ipos/{ipo_id}/anchor").json()
    checks = {c["name"]: c["ok"] for c in an["checks"]}
    assert checks["QIB portion (incl. anchor) vs the RHP's QIB share of the net offer"] is True
    assert checks["Retail portion vs the RHP's share of the net offer"] is True and an["gaps"] == []
    fields = {f["field"]: f for f in client.get(f"/api/ipos/{ipo_id}/fields").json()["fields"]}
    assert fields["price_band_lower"]["confidence"] == "AMBER"  # the sheet prints the floor price once
    assert fields["anchor_shares_allocated"]["source"]["file_name"] == "Post anchor parameters.pdf"

    # A second snapshot is a second source: where it agrees, a single-location reading becomes GREEN;
    # where it disagrees (the cap price), the field goes blank and to the conflict register.
    other = upload(client, ipo_id, nse_pdf(price_upper="710"), name="Issue information.pdf",
                   doc_type="nse_post_anchor").json()
    assert client.post(f"/api/documents/{other['id']}/extract").json()["status"] == "done"
    fields = {f["field"]: f for f in client.get(f"/api/ipos/{ipo_id}/fields").json()["fields"]}
    assert fields["price_band_lower"]["confidence"] == "GREEN" and fields["price_band_lower"]["value"] == "665"
    assert "agreement: matches Post anchor parameters.pdf p1" in fields["employee_discount"]["checks_passed"]
    cap = client.get(f"/api/ipos/{ipo_id}/fields/price_band_upper/history").json()[-1]
    assert cap["value"] is None and cap["status"] == "conflict" and "sources disagree" in " ".join(cap["checks_failed"])
    assert client.get(f"/api/ipos/{ipo_id}/fields", params={"confidence": "RED"}).json()["counts"]["RED"] >= 1

    xlsx = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx").content
    ws = openpyxl.load_workbook(io.BytesIO(xlsx))["Anchor book"]
    assert ws["D11"].value.startswith("=SUM(") and ws["B35"].value == INVESTORS[0][1][0]
    note = client.get(f"/api/ipos/{ipo_id}/note").json()
    assert "Anchor book" in [s["title"] for s in note["sections"]]


# --- the real Tonbo documents (skipped when the public files are not downloaded) ----------

@pytest.mark.skipif(not os.path.exists(LETTER_PATH), reason="Tonbo anchor letter not downloaded")
def test_real_anchor_letter():
    with open(LETTER_PATH, "rb") as fh:
        analysis = analyse_pdf(fh.read(), "anchor_letter")
    r = {x.field: x for x in analysis.results}
    main_table = next(t for t in analysis.anchor_tables if t.kind == "anchor")
    assert [row.serial for row in main_table.rows] == list(range(1, 44)) and main_table.pages == [1, 2, 3, 4]
    assert r["anchor_shares_allocated"].value == Decimal(3648013)
    assert r["anchor_total_amount"].value == Decimal("2553609100.00")
    assert r["anchor_allocation_price"].value == Decimal("700.00") and r["anchor_allocation_date"].value == "2026-10-14"
    assert sum(r[f"anchor_investor_{s:03d}_shares"].value for s in range(1, 44)) == Decimal(3648013)
    assert r["anchor_mf_schemes"].value == 25 and r["anchor_mf_schemes"].confidence is Confidence.GREEN
    assert r["anchor_investor_001_name"].value == "SBI INFRASTRUCTURE FUND"
    assert r["anchor_investor_001_category"].value == "domestic_mutual_fund"
    # Row 38's fund code wraps inside the token in the main table ("PENSPRESER10" / "4") and is
    # printed whole in the life insurer sub-table: the two printings still match, and the name
    # kept is the unwrapped one.
    assert r["anchor_investor_038_category"].value == "life_insurer"
    assert r["anchor_investor_038_name"].value.endswith("PENSPRESER104)")
    assert r["anchor_investor_038_name"].confidence is Confidence.GREEN
    assert sum(1 for s in range(1, 44) if r[f"anchor_investor_{s:03d}_category"].value == "life_insurer") == 9
    assert r["anchor_insurer_shares"].value == Decimal(285810)
    assert r["anchor_insurer_shares"].confidence is Confidence.GREEN
    assert not [x for x in analysis.results if x.confidence is Confidence.RED]
    records = to_records(analysis.results, analysis.specs, IPO, uuid4(), "letter.pdf")
    an = analyse_anchor(IPO, [*records, *tonbo_like(*RHP_OFFER)])
    assert metric(an, "anchor_book_crore").result == Decimal("255.36091")
    assert metric(an, "anchor_top10_pct").result.quantize(Decimal("0.01")) == Decimal("51.37")
    assert {c.name for c in an.checks if c.ok is False} == set()
    assert metric(an, "anchor_life_insurer_shares").result == Decimal(285810)


REAL_DOCS = [(LETTER_PATH, "anchor_letter", "tonbo_anchor_letter", 230),
             (PARAMS_PATH, "nse_post_anchor", "tonbo_nse_post_anchor", 18),
             (ISSUE_INFO_PATH, "nse_post_anchor", "tonbo_nse_issue_info", 12)]


@pytest.mark.skipif(not all(os.path.exists(p) for p, *_ in REAL_DOCS), reason="Tonbo NSE documents not downloaded")
def test_tonbo_anchor_scores(tmp_path):
    out = tmp_path / "report.md"
    args = [x for path, doc_type, key, _ in REAL_DOCS for x in ("--doc", f"{path}:{doc_type}:{KEYS}/{key}.yaml")]
    assert main([*args, "--out", str(out)]) == 0  # no silent errors
    text = out.read_text("utf-8")
    for path, _, _, n in REAL_DOCS:
        assert f"| {os.path.basename(path)} | development | {n} | 0 | 100.0% |" in text


def test_answer_keys_are_internally_consistent():
    letter = load_key(f"{KEYS}/tonbo_anchor_letter.yaml")
    v = {x.field: x.value for x in letter.values}
    rows = range(1, 44)
    assert sum(v[f"anchor_investor_{s:03d}_shares"] for s in rows) == v["anchor_shares_allocated"]
    assert sum(v[f"anchor_investor_{s:03d}_amount"] for s in rows) == v["anchor_total_amount"]
    for s in rows:
        p = f"anchor_investor_{s:03d}"
        assert v[f"{p}_amount"] == v[f"{p}_shares"] * v[f"{p}_price"]
        share = (v[f"{p}_shares"] / v["anchor_shares_allocated"] * 100).quantize(Decimal("0.01"))
        assert abs(share - v[f"{p}_pct"]) <= Decimal("0.01")
    assert v["anchor_mf_amount"] == v["anchor_mf_shares"] * v["anchor_allocation_price"]
    assert v["anchor_insurer_amount"] == v["anchor_insurer_shares"] * v["anchor_allocation_price"]
    nse = {x.field: x.value for x in load_key(f"{KEYS}/tonbo_nse_post_anchor.yaml").values}
    assert nse["nii_shares"] == nse["nii_big_shares"] + nse["nii_small_shares"]
    assert (nse["qib_shares_net_of_anchor"] + nse["nii_shares"] + nse["retail_shares"]
            + nse["employee_reservation_shares"] == nse["total_issue_shares_ex_anchor"])
    assert nse["total_issue_shares_ex_anchor"] + nse["anchor_shares_allocated"] == nse["offer_for_sale_shares"]
    info = {x.field: x.value for x in load_key(f"{KEYS}/tonbo_nse_issue_info.yaml").values}
    assert all(info[k] == nse[k] for k in info)  # the two NSE snapshots agree
    assert nse["anchor_shares_allocated"] == v["anchor_shares_allocated"]
    assert load_specs("anchor_letter")[1] and load_specs("nse_post_anchor")[1]
