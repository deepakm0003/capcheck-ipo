"""The workbook is checked by evaluating its formulas independently (pycel ignores the cached
values), so these tests prove the Excel formulas themselves give the engine's answers."""

import io
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import openpyxl
import pytest
from pycel import ExcelCompiler

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.engine.band import build_band
from capcheck.engine.working import build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.policy.engine import evaluate, load_policy
from capcheck.store.repo import IPORecord
from tests.test_working import IPO, fld, fresh_issue_ipo, tonbo_like


def workbook(fields, **analyst):
    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    facts = replace(w.facts, **analyst)
    policy = load_policy()
    data = build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, facts, policy), facts=facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 14, tzinfo=UTC), band=build_band(IPO, fields))
    return data, w


def compile_book(data: bytes, tmp_path):
    """Strip every cached value (openpyxl saves formulas only), so pycel must calculate each
    formula itself instead of reading the engine's numbers back."""
    wb = openpyxl.load_workbook(io.BytesIO(data))
    path = tmp_path / "working.xlsx"
    wb.save(path)
    assert openpyxl.load_workbook(path, data_only=True)["Working"]["B14"].value is None  # no cache left
    return openpyxl.load_workbook(path), ExcelCompiler(filename=str(path))


def find_row(ws, label: str) -> int:
    return next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == label)


def test_every_formula_evaluates_and_agrees_with_the_engine(tmp_path):
    data, _ = workbook(tonbo_like(), free_float_pct=Decimal("21.25"))
    wb, xl = compile_book(data, tmp_path)
    assert wb.sheetnames == ["Cover", "Working", "Price band", "Valuation", "Reconciliation", "Policy", "Allotment",
                             "Anchor book", "Exceptions", "Conflicts", "Sources"]
    formulas = [f"{ws.title}!{c.coordinate}" for ws in wb.worksheets for row in ws.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert len(formulas) > 80
    errors = [(a, v) for a in formulas if isinstance(v := xl.evaluate(a), str) and v.startswith("#")]
    assert not errors
    assert xl.evaluate("Reconciliation!B3") == 0 and xl.evaluate("Reconciliation!B4") >= 10
    agrees = [xl.evaluate(f"Reconciliation!G{r}") for r in range(6, wb["Reconciliation"].max_row + 1)]
    assert set(agrees) == {"yes"}


def test_formulas_are_live(tmp_path):
    data, _ = workbook(tonbo_like())
    wb, xl = compile_book(data, tmp_path)
    working, sources = wb["Working"], wb["Sources"]
    mcap = f"Working!B{find_row(working, 'Market capitalisation at price used')}"
    assert xl.evaluate(mcap) == pytest.approx(4009.747)
    cap_row = next(r for r in range(5, sources.max_row + 1) if sources.cell(r, 2).value == "price_band_upper")
    xl.set_value(f"Sources!E{cap_row}", 600)
    assert xl.evaluate(mcap) == pytest.approx(57282100 * 600 / 1e7)


def test_document_figures_recomputed_on_the_sheet(tmp_path):
    data, _ = workbook(tonbo_like())
    wb, xl = compile_book(data, tmp_path)
    r = find_row(wb["Working"], "Market cap at cap price")
    assert xl.evaluate(f"Working!B{r}") == pytest.approx(40097.47)  # in the document's unit, INR million
    assert xl.evaluate(f"Working!E{r}") == "yes"


def test_unverified_input_is_shown_not_used(tmp_path):
    amber = fld("employee_discount", "65", unit="INR", confidence=Confidence.AMBER,
                status=ValidationStatus.NEEDS_REVIEW)
    data, _ = workbook(tonbo_like(amber))
    wb, xl = compile_book(data, tmp_path)
    working = wb["Working"]
    assert working.cell(find_row(working, "Employee discount (INR per share)"), 2).value == "AMBER: not verified"
    assert xl.evaluate(f"Working!B{find_row(working, 'Offer size, net of employee discount')}").startswith("input")
    exceptions = list(wb["Exceptions"].iter_rows(min_row=5, values_only=True))
    row = next(x for x in exceptions if x[3] == "employee_discount")
    assert row[1] == "Medium" and "blocks a calculation" in row[7]
    assert xl.evaluate("Reconciliation!B3") == 0  # both say "not calculated"


def test_conflict_is_registered_and_withheld(tmp_path):
    conflict = fld("pat", None, "FY26", "INR million", confidence=Confidence.RED, status=ValidationStatus.CONFLICT)
    failed = ("agreement: sources disagree (p94: 508.80; p334: 580.80)",)
    conflict = conflict.model_copy(update={"checks_failed": failed})
    data, _ = workbook(tonbo_like(conflict))
    wb, xl = compile_book(data, tmp_path)
    rows = list(wb["Conflicts"].iter_rows(min_row=5, values_only=True))
    assert rows[0][1] == "pat" and "p94: 508.80; p334: 580.80" in rows[0][3] and rows[0][5] == "open"
    assert xl.evaluate("Cover!B" + str(find_row(wb["Cover"], "Open conflicts"))) == 1
    exceptions = list(wb["Exceptions"].iter_rows(min_row=5, values_only=True))
    assert exceptions[0][1] == "High" and exceptions[0][2] == "Sources disagree"


def test_register_shows_the_suggestion_and_the_resolution(tmp_path):
    from uuid import uuid4

    from capcheck.domain.records import SourceReading, SourceRef

    def reading(name, page, value, rank, authority):
        src = SourceRef(document_id=uuid4(), file_name=name, page=page, quote=f"lot {value}")
        return SourceReading(value=Decimal(value), unit="count", source=src, doc_type="x", rank=rank,
                             authority=authority)

    readings = (reading("NSE.pdf", 1, "20", 1, "stock exchange"), reading("RHP.pdf", 94, "21", 2, "offer document"))
    failed = ("agreement: sources disagree (NSE.pdf p1: 20 count; RHP.pdf p94: 21 count)",)
    open_one = fld("min_bid_lot", None, None, "count", confidence=Confidence.RED,
                   status=ValidationStatus.CONFLICT).model_copy(update={
                       "checks_failed": failed, "readings": readings,
                       "note": "Suggested: 20 count from NSE.pdf page 1 (stock exchange, which ranks above offer "
                               "document). A person must confirm it."})
    settled = fld("face_value", Decimal(2), None, "INR").model_copy(update={
        "checks_failed": ("agreement: sources disagree (NSE.pdf p1: 2 INR; RHP.pdf p94: 1 INR)",),
        "readings": readings, "created_by": "maker.1", "reason": "Exchange data takes precedence",
        "source": readings[0].source})
    data, _ = workbook(tonbo_like(open_one, settled))
    wb, xl = compile_book(data, tmp_path)
    rows = {r[1]: r for r in wb["Conflicts"].iter_rows(min_row=5, values_only=True) if r[1]}
    assert rows["min_bid_lot"][5] == "open" and "Suggested: 20 count from NSE.pdf page 1" in rows["min_bid_lot"][3]
    face = rows["face_value"]
    assert face[4] == "2 INR (NSE.pdf p1)" and face[5] == "resolved"
    assert face[6] == "Exchange data takes precedence" and face[7] == "maker.1"
    assert xl.evaluate("Cover!B" + str(find_row(wb["Cover"], "Open conflicts"))) == 1


def test_no_conflicts_says_what_was_checked(tmp_path):
    data, _ = workbook(tonbo_like())
    wb, _ = compile_book(data, tmp_path)
    assert wb["Conflicts"]["B5"].value == "No conflicts found."


def test_policy_live_checks_match_engine(tmp_path):
    data, _ = workbook(tonbo_like(), free_float_pct=Decimal("8"))
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Policy"]
    live = {ws.cell(r, 1).value: (ws.cell(r, 7).value, xl.evaluate(f"Policy!H{r}"))
            for r in range(1, ws.max_row + 1) if str(ws.cell(r, 8).value).startswith("=")}
    assert live["min_market_cap"] == ("pass", "pass")
    assert live["min_free_float"] == ("fail", "fail")
    assert live["profitability_3y"] == ("conditional", "conditional")


def test_workbook_is_readable_without_recalculation():
    data, _ = workbook(tonbo_like())
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)  # cached values only
    working = wb["Working"]
    assert working.cell(find_row(working, "Market capitalisation at price used"), 2).value == pytest.approx(4009.747)


def test_price_band_sheet_calculates_both_ends_live(tmp_path):
    fields = tonbo_like(fld("qib_portion_pct", "50", unit="percent"),
                        fld("anchor_portion_pct_of_qib", "60", unit="percent"),
                        fld("market_cap_at_floor_million", "38000.00", unit="INR million"))
    data, _ = workbook(fields)
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Price band"]
    band = build_band(IPO, fields)
    first = find_row(ws, "Figure") + 1
    for i, row in enumerate(band.rows):
        r = first + i
        assert round(xl.evaluate(f"'Price band'!B{r}"), 6) == round(float(row.floor), 6)
        assert round(xl.evaluate(f"'Price band'!C{r}"), 6) == round(float(row.cap), 6)
        assert xl.evaluate(f"'Price band'!G{r}") == "yes"
    assert round(xl.evaluate("'Price band'!B6"), 6) == round(float(band.width_pct / 100), 6)
    printed = [ws.cell(r, 6).value for r in range(first + len(band.rows), ws.max_row + 1)
               if ws.cell(r, 2).value in ("lower band", "upper band")]
    assert "NO" in printed  # the wrong lower-band market cap is flagged


def test_allotment_sheet_formulas_agree_with_the_engine(tmp_path):
    from capcheck.engine.allotment import LimitsBook, evaluate_limits, plan_allotment

    fields = tonbo_like(fld("qib_portion_pct", "50", unit="percent"),
                        fld("anchor_portion_pct_of_qib", "60", unit="percent"), fld("min_bid_lot", "21", unit="count"))
    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    policy = load_policy()
    times = [Decimal(25), Decimal(50), Decimal(3)]
    plan = plan_allotment(IPO, w, policy.rules, application_crore=Decimal("500"), times=times,
                          existing_shares=Decimal("1000"), bank_capital_and_reserves_crore=Decimal("5000"),
                          days_blocked=Decimal(3), cost_of_funds_pct=Decimal("6.75"))
    book = LimitsBook(net_worth_crore=Decimal("1000"), capital_and_reserves_crore=Decimal("5000"), lines=[
        {"id": "dcme", "name": "Direct", "kind": "regulatory", "basis": "capital_and_reserves", "pct": "20",
         "current_exposure_crore": "100"},
        {"id": "scrip", "name": "Single scrip", "kind": "internal", "basis": "net_worth", "pct": "10",
         "current_exposure_crore": "0"}])
    limits = evaluate_limits(book, Decimal("500"), "mainboard")
    facts = replace(w.facts, bank_existing_shares=Decimal("1000"))
    data = build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, facts, policy), facts=facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 14, tzinfo=UTC), allotment=plan, limits=limits,
                                  limits_book=book, oversubscription_times=times)
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Allotment"]
    formulas = [f"Allotment!{c.coordinate}" for row in ws.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert not [(a, v) for a in formulas if isinstance(v := xl.evaluate(a), str) and v.startswith("#")]
    assert round(xl.evaluate("Allotment!B6"), 6) == 595.842254  # full book via the Working sheet
    assert xl.evaluate("Allotment!B7") == "yes"
    first = find_row(ws, "Times subscribed") + 1
    for i, s_ in enumerate(plan.scenarios):
        r = first + i
        assert xl.evaluate(f"Allotment!D{r}") == float(s_.shares)
        assert xl.evaluate(f"Allotment!K{r}") == "yes"
        assert xl.evaluate(f"Allotment!I{r}") == ("yes" if s_.holding_ok else "NO")
    assert xl.evaluate(f"Allotment!I{first + 2}") == "NO"  # 3x: a 166 cr allotment is above 1% of the company
    for i, s_ in enumerate(plan.scenarios):  # statutory 30% limit at paid-up value
        assert round(xl.evaluate(f"Allotment!L{first + i}"), 9) == round(float(s_.paid_up_value_crore), 9)
        assert xl.evaluate(f"Allotment!M{first + i}") == ("yes" if s_.statutory_ok else "NO")
    stat = find_row(ws, "Statutory holding limit (INR crore, paid-up value)")
    assert round(xl.evaluate(f"Allotment!B{stat}"), 9) == float(plan.statutory_limit_crore)
    cof = find_row(ws, "Cost of funds while blocked (INR crore)")
    assert round(xl.evaluate(f"Allotment!B{cof}"), 9) == round(float(plan.cost_of_funds_crore), 9)
    head = find_row(ws, "Limit")
    live = [xl.evaluate(f"Allotment!K{head + 1 + i}") for i in range(len(limits))]
    assert live == [r.status for r in limits] == ["pass", "fail"]
    # The full book row is reconciled to the engine like every other Working metric.
    rec = wb["Reconciliation"]
    names = [rec.cell(r, 1).value for r in range(6, rec.max_row + 1)]
    assert {"net_offer_shares", "anchor_portion_shares", "full_book"} <= set(names)
    assert set(xl.evaluate(f"Reconciliation!G{r}") for r in range(6, rec.max_row + 1)) == {"yes"}


@pytest.mark.parametrize("employee", [True, False])
def test_fresh_issue_and_no_reservation_agree_with_the_engine(tmp_path, employee):
    """An IPO with a fresh issue (derived from the share counts) and, in one case, no employee
    reservation: every formula evaluates and agrees with the engine, anchor sheet included."""
    data, w = workbook(fresh_issue_ipo(employee=employee), free_float_pct=Decimal("21.25"))
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Working"]
    offered = find_row(ws, "Shares offered (fresh issue + offer for sale)")
    assert xl.evaluate(f"Working!B{offered}") == 14891946
    assert xl.evaluate(f"Working!B{find_row(ws, 'Fresh issue (shares)')}") == 2717900
    formulas = [f"{s.title}!{c.coordinate}" for s in wb.worksheets for row in s.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert not [(a, v) for a in formulas if isinstance(v := xl.evaluate(a), str) and v.startswith("#")]
    agrees = [xl.evaluate(f"Reconciliation!G{r}") for r in range(6, wb["Reconciliation"].max_row + 1)]
    assert set(agrees) == {"yes"}
    recon = {wb["Reconciliation"].cell(r, 1).value for r in range(6, wb["Reconciliation"].max_row + 1)}
    assert {"offered_shares", "fresh_issue_shares", "offer_size"} <= recon
    if not employee:
        row = find_row(ws, "Employee reservation (shares)")
        assert ws.cell(row, 2).value == 0 and "taken as 0" in ws.cell(row, 8).value
