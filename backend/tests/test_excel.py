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
from capcheck.engine.working import build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.policy.engine import evaluate, load_policy
from capcheck.store.repo import IPORecord
from tests.test_working import IPO, fld, tonbo_like


def workbook(fields, **analyst):
    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    w = build_working(IPO, fields)
    facts = replace(w.facts, **analyst)
    policy = load_policy()
    data = build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, facts, policy), facts=facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 14, tzinfo=UTC))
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
    assert wb.sheetnames == ["Cover", "Working", "Reconciliation", "Policy", "Exceptions", "Conflicts", "Sources"]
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
