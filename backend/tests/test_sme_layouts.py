"""Layouts met on SME-platform prospectuses: dates in one heading line, "May-2026", two columns of the
same year, a bare "Total" on each side of the balance sheet, statements bound in with their own page
numbers. Every figure is invented, except the arithmetic check on the answer keys."""

from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from capcheck.domain.records import Confidence
from capcheck.evaluation.score import KeyValue, Outcome, judge, load_key
from capcheck.extract.basis import find_basis_statement
from capcheck.extract.basis_tables import _END_OF_TABLE, _NOT_A_NAME, read_date_tables, read_peer_table
from capcheck.extract.candidates import clean_label
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap, _offset_for, find_toc_page
from capcheck.pdf.tables import read_table
from tests.test_sections import page
from tests.test_working import fld

FONT = 8


def _put(pg: pymupdf.Page, x: float, y: float, text: str, right: bool = False) -> None:
    if right:
        x -= pymupdf.get_text_length(text, fontsize=FONT)
    pg.insert_text((x, y), text, fontsize=FONT)


def _page(build):
    doc = pymupdf.open()
    build(doc.new_page(width=842, height=595))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def _sheet(headings, rows, title="Restated Statement of Assets and Liabilities (Rs. in lakh)"):
    cols = (480, 600, 720)

    def build(pg):
        _put(pg, 60, 50, title)
        _put(pg, 60, 80, "Particulars")
        for x, h in zip(cols, headings, strict=False):
            _put(pg, x, 80, h, right=True)
        y = 100
        for label, figures in rows:
            _put(pg, 60, y, label)
            for x, f in zip(cols, figures, strict=False):
                _put(pg, x, y, f, right=True)
            y += 14
    return build


BALANCE = [
    ("Share capital", ("100.00", "90.00")), ("Reserves and surplus", ("250.00", "210.00")),
    ("Long-term borrowings", ("50.00", "60.00")), ("Short-term borrowings", ("40.00", "30.00")),
    ("Trade payables", ("60.00", "50.00")), ("Total", ("500.00", "440.00")),
    ("Property, plant and equipment", ("200.00", "190.00")), ("Inventories", ("120.00", "100.00")),
    ("Trade receivables", ("90.00", "80.00")), ("Cash and bank balances", ("70.00", "50.00")),
    ("Other current assets", ("20.00", "20.00")), ("Total", ("500.00", "440.00")),
]


def _rows(table):
    return {(r.label, i): r for i, r in enumerate(table.rows)}


def test_a_balance_sheet_that_adds_up_confirms_its_own_lines():
    table = read_table(_page(_sheet(("March 31, 2026", "March 31, 2025"), BALANCE)))
    lines = [r for r in table.rows if r.cells]
    assert len(lines) == len(BALANCE)
    assert all(r.foots == frozenset({0, 1}) for r in lines)


def test_one_wrong_digit_stops_that_column_confirming_itself():
    wrong = [("Inventories", ("120.00", "101.00")) if label == "Inventories" else (label, f) for label, f in BALANCE]
    table = read_table(_page(_sheet(("March 31, 2026", "March 31, 2025"), wrong)))
    inventories = next(r for r in table.rows if r.label == "Inventories")
    capital = next(r for r in table.rows if r.label == "Share capital")
    assert inventories.foots == frozenset({0})
    assert capital.foots == frozenset({0, 1})  # the other side still adds up


def test_two_bare_totals_are_told_apart():
    table = read_table(_page(_sheet(("March 31, 2026", "March 31, 2025"), BALANCE)))
    first, second = (r for r in table.rows if r.label == "Total")
    assert second.context == "assets"
    assert first.context != "assets"


@pytest.mark.parametrize(("headings", "periods"), [
    (("May-2026", "March-2026", "March-2025"), ["May-2026", "FY26", "FY25"]),
    (("31-05-2026", "31-03-2026", "31-03-2025"), ["May-2026", "FY26", "FY25"]),
])
def test_short_dates_head_the_columns(headings, periods):
    rows = [("Revenue from operations", ("40.00", "200.00", "180.00")), ("Other income", ("1.00", "4.00", "3.00")),
            ("Total income", ("41.00", "204.00", "183.00"))]
    table = read_table(_page(_sheet(headings, rows, "Restated Statement of Profit and Loss (Rs. in lakh)")))
    assert [c.period for c in table.columns] == periods


def test_the_first_chapters_settle_the_page_offset():
    """Bound-in statements shift most pages by ten; the contents page still counts from the front."""
    names = ["GENERAL", "RISK FACTORS", "THE ISSUE", "CAPITAL STRUCTURE"]
    entries = [(n, 10 + 5 * i) for i, n in enumerate(names)]
    pages = [page(0, ["TABLE OF CONTENTS"])]
    for n in range(2, 91):
        printed = n - 2 if n < 35 else n - 12
        title = next((t for t, at in entries if at == n - 2), "text")
        pages.append(page(n - 1, [title], printed))
    assert _offset_for(pages, entries, 1) == 2


def test_a_net_worth_heading_row_with_a_financial_year_is_a_row_not_a_heading():
    def build(pg):
        _put(pg, 60, 60, "3. Return on Net Worth (RoNW)")
        _put(pg, 60, 80, "Period / Year ended")
        _put(pg, 400, 80, "RoNW (%)")
        _put(pg, 500, 80, "Weight")
        for i, (y, v, w) in enumerate((("2026", "21.00%", "3"), ("2025", "22.00%", "2"), ("2024", "14.00%", "1"))):
            _put(pg, 60, 100 + 14 * i, f"Financial Year ended on March 31, {y}")
            _put(pg, 400, 100 + 14 * i, v)
            _put(pg, 510, 100 + 14 * i, w)
    found = {(c.field, c.period): c.value for c in read_date_tables(_page(build))[0]}
    assert found[("ronw_reported", "FY26")] == Decimal("21.00")
    assert found[("ronw_reported", "FY24")] == Decimal("14.00")


def test_a_company_that_does_not_have_a_subsidiary_reports_standalone_figures():
    pages = [page(0, ["CONTENTS"]),
             page(1, ["Restated Financial Information of our Company for Fiscal 2026 and Fiscal 2025."]),
             page(2, ["As on the date of this Red Herring Prospectus, our Company does not have a subsidiary."]),
             page(3, ["The Company's standalone financial statements are presented in Indian Rupees."])]
    statement = find_basis_statement(pages, SectionMap([], 1, 0))
    assert statement is not None and statement.all_standalone and statement.page == 3


@pytest.mark.parametrize(("printed", "label"), [
    ("G Profit after tax", "Profit after tax"), ("a. Share Capital", "Share Capital"),
])
def test_serial_letters_are_not_part_of_the_name(printed, label):
    assert clean_label(printed).lower() == label.lower()


@pytest.mark.parametrize(("expected", "read", "same"), [
    ("BSE Limited", "BSE", True), ("National Stock Exchange of India Limited", "NSE", True),
    ("KFIN TECHNOLOGIES LIMITED", "Kfin Technologies Limited", True), ("BSE Limited", "NSE", False),
])
def test_the_scorer_compares_names_not_capitals(expected, read, same):
    key = KeyValue("registrar", None, "text", expected, 1)
    got = fld("registrar", "1", unit="text").model_copy(update={"value": read, "confidence": Confidence.GREEN})
    assert judge(key, got) is (Outcome.CORRECT_GREEN if same else Outcome.WRONG_GREEN)


@pytest.mark.parametrize("name", ["malasaree", "riyaasat", "shanti", "adon", "ajpackaging", "motheragri", "shreyas"])
def test_sme_answer_keys_agree_with_the_documents_own_arithmetic(name):
    key = load_key(Path(__file__).parents[1] / "eval" / "answer_keys" / f"sme_{name}_rhp.yaml")
    v = {(k.field, k.period): k.value for k in key.values}
    periods = {p for f, p in v if f == "total_income"}
    assert len(periods) >= 3
    for p in periods:
        income = v[("revenue_from_operations", p)] + v[("other_income", p)]
        assert abs(income - v[("total_income", p)]) <= Decimal("0.02")
        assert v.get(("pat", p), 0) < v[("profit_before_tax", p)]  # left out where two PATs are printed
    if ("post_offer_shares", None) in v:  # one key leaves the count out
        assert v[("issued_capital_shares", None)] + v[("fresh_issue_shares", None)] == v[("post_offer_shares", None)]


def test_a_contents_page_without_its_title_is_found():
    chapters = [f"CHAPTER {chr(65 + i)} OF THE ISSUE {'.' * 20} {10 + i}" for i in range(24)]
    pages = [page(0, ["RED HERRING PROSPECTUS"]),
             page(1, ["Red Herring Prospectus", f"SECTION I: GENERAL {'.' * 20} 3", *chapters]), page(2, ["text"])]
    assert find_toc_page(pages).number == 2
    assert find_toc_page([page(0, ["RED HERRING PROSPECTUS", *chapters[:5]])]) is None


def test_one_sentence_can_split_the_periods_into_standalone_and_consolidated():
    pages = [page(0, ["CONTENTS"]), page(1, [
        "derived from the Restated Standalone Financial Information as at and for the Financial Year ended",
        "March 31, 2026 and stub period ended June 30, 2026 and Restated Consolidated Financial Information",
        "for Years ended March 31, 2025 and March 31, 2024. The summary should be read with the notes."])]
    statement = find_basis_statement(pages, SectionMap([], 1, 0))
    assert statement.standalone_periods == frozenset({"FY26", "Jun-2026"})
    assert not statement.all_standalone and statement.page == 2


def test_no_subsidiary_at_the_reporting_date_means_standalone():
    note = page(1, ["1) The Company does not have any holding company or subsidiary company as at the reporting date"])
    rule = page(2, ["Average of Rs. 15 crs. on a restated consolidated basis, in preceding 3 years"])
    group = page(3, ["Restated Consolidated Financial Information of the Group"])
    front = page(0, ["CONTENTS"])
    assert find_basis_statement([front, note, rule], SectionMap([], 1, 0)).all_standalone
    assert find_basis_statement([front, note, rule, group], SectionMap([], 1, 0)) is None


def test_a_single_figure_beside_the_weights_is_the_value_wherever_it_is_set():
    def build(pg):
        _put(pg, 60, 60, "Fiscal")
        _put(pg, 294, 60, "RONW (%)")
        _put(pg, 425, 60, "Weight")
        for i, (y, v, w) in enumerate((("2026", "80.00%", "3"), ("2025", "60.00%", "2"), ("2024", "40.00%", "1"))):
            _put(pg, 60, 76 + 15 * i, f"Financial year ended March 31, {y}")
            _put(pg, 383, 76 + 15 * i, v)
            _put(pg, 548, 76 + 15 * i, w)
        _put(pg, 60, 121, "Weighted average")
        _put(pg, 520, 121, "66.67%")
        _put(pg, 60, 136, "Stub period ended 31st January, 2027 (not annualised)")
        _put(pg, 522, 136, "20.00%")
    cands, weights = read_date_tables(_page(build))
    found = {(c.field, c.period): c.value for c in cands}
    assert found == {("ronw_reported", "FY26"): Decimal("80.00"), ("ronw_reported", "FY25"): Decimal("60.00"),
                     ("ronw_reported", "FY24"): Decimal("40.00"), ("weighted_average_ronw", None): Decimal("66.67"),
                     ("ronw_reported", "Jan-2027"): Decimal("20.00")}
    assert weights[("ronw_reported", "FY26")] == 3


def test_a_date_broken_after_its_month_heads_its_column():
    def build(pg):
        _put(pg, 60, 50, "Financial KPIs (Rs. in lakhs)")
        for x, day, year in ((400, "31-March-", "2026"), (520, "31-March-", "2025")):
            _put(pg, x, 70, day)
            _put(pg, x + 12, 81, year)
        for i, (label, a, b) in enumerate((("Total Income", "410.00", "380.00"), ("EBITDA", "60.00", "50.00"),
                                           ("PAT", "30.00", "20.00"))):
            _put(pg, 60, 100 + 14 * i, label)
            _put(pg, 440, 100 + 14 * i, a, right=True)
            _put(pg, 560, 100 + 14 * i, b, right=True)
    assert [c.period for c in read_table(_page(build)).columns] == ["FY26", "FY25"]


def test_an_annexure_and_note_number_is_not_part_of_the_name():
    assert clean_label("Other Income II-2") == "Other Income"


def test_the_auditors_report_on_consolidated_statements_states_the_basis():
    front = page(0, ["CONTENTS"])
    lines = ["We have examined the attached Restated Consolidated Financial Information of the Company comprising",
             "the Restated Consolidated Statement of Assets and Liabilities as at June 30, 2026, March 31, 2026"]
    statement = find_basis_statement([front, page(1, lines)], SectionMap([], 1, 0))
    assert statement.page == 2 and not statement.standalone_periods and not statement.all_standalone
    # one year reported on its own is standalone, and a report that names no periods states no basis
    mixed = [*lines, "and the Restated Standalone Statement of Assets and Liabilities as at March 31, 2024"]
    assert find_basis_statement([front, page(1, mixed)], SectionMap([], 1, 0)).standalone_periods == {"FY24"}
    assert find_basis_statement([front, page(1, lines[:1])], SectionMap([], 1, 0)) is None


def _peer_page(pg):
    _put(pg, 60, 100, "S. No.")
    for x, t in ((110, "Name of the Company"), (290, "Face Value"), (360, "CMP"), (410, "EPS"), (460, "PE Ratio"),
                 (520, "NAV")):
        _put(pg, x, 100, t)
    rows = (("1", "Our Company Limited", "10.00", "[●]", "5.37", "[●]", "40.57"),
            ("2", "First Peer Trading Limited", "10.00", "55.00", "5.75", "9.57", "35.59"),
            ("3", "Second Peer Limited", "10.00", "88.73", "2.54", "34.93", "12.49"))
    for i, row in enumerate(rows):
        for x, t in zip((60, 110, 290, 360, 410, 460, 520), row, strict=True):
            _put(pg, x, 120 + 16 * i + (14 if i else 0), t)
    _put(pg, 60, 136, "Peer Group")


def test_a_serial_number_is_never_a_peer_name():
    table = read_peer_table(_page(_peer_page))
    peers = [(r.name, str(r.cells["pe"][1])) for r in table.rows if not r.is_issuer]
    assert peers == [("First Peer Trading Limited", "9.57"), ("Second Peer Limited", "34.93")]


@pytest.mark.parametrize("text,is_name", [("2", False), ("(Consolidated)", False), ("3.", False),
                                          ("N R Vandana Ltd", True), ("3M India Limited", True)])
def test_what_is_not_a_company_name(text, is_name):
    assert (_NOT_A_NAME.match(text) is None) is is_name


@pytest.mark.parametrize("text,ends", [("88.73 1.00 2.54", False), ("(Mala) 31, 2026", False),
                                       ("1. Net worth means", True), ("(ii) as certified", True), ("Notes:", True)])
def test_a_price_below_a_hundred_does_not_end_the_peer_table(text, ends):
    assert bool(_END_OF_TABLE.match(text)) is ends
