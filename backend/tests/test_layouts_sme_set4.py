"""Layouts and wordings met on the 21 SME prospectuses of the fourth held-out run (26 December 2026).
Every figure and name is invented."""

from dataclasses import replace
from decimal import Decimal

import pymupdf
import pytest

from capcheck.domain.numbers import Unit
from capcheck.extract.basis import consolidated_pages, find_basis_statement
from capcheck.extract.basis_tables import _WEIGHTED_ROW, _without_standalone
from capcheck.extract.candidates import (
    Candidate,
    _table_candidates,
    _text_candidates,
    clean_label,
    extract_candidates,
    label_matches,
    load_specs,
    page_tables,
)
from capcheck.extract.ratio_rows import read_ratio_rows
from capcheck.extract.verify import _one_off
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import Section, SectionMap, parse_toc
from capcheck.pdf.tables import read_table
from tests.test_layouts_december import _lines, _page, _put
from tests.test_sections import page

SPECS = {s.id: s for s in load_specs()[1]}
EMPTY = SectionMap([], 1, 0)
COLS = (330, 420, 510)


def _read(pg_fn):
    doc = pymupdf.open()
    pg_fn(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def _values(field, table):
    return {c.period: str(c.value) for c in _table_candidates(SPECS[field], table, "X")}


# --- headings -----------------------------------------------------------------------------------

@pytest.mark.parametrize(("heads", "periods"), [
    (("30-09-26", "31-03-26", "31-03-25"), ["Sep-2026", "FY26", "FY25"]),
    (("31/Mar/26", "31/Mar/25", "31/Mar/24"), ["FY26", "FY25", "FY24"]),
    (("30 Sept 2025", "31 March 2025", "31 March 2024"), ["Sep-2025", "FY25", "FY24"]),
])
def test_dates_with_short_years_or_months(heads, periods):
    rows = [("Other income", ("11.20", "12.30", "13.40")), ("Finance costs", ("4.10", "5.20", "6.30"))]
    table = read_table(_page(rows,
                             heads=[(90, heads)], cols=COLS))
    assert [c.period for c in table.columns] == periods


def test_a_heading_row_of_days_and_months_is_not_data():
    def build(pg):
        _put(pg, 50, 40, "Restated Statement of Assets and Liabilities")
        for x in (420, 510):
            _put(pg, x, 78, "31 March", right=True)
        _put(pg, 420, 90, "2025", right=True)
        _put(pg, 510, 90, "2024", right=True)
        for i, (name, a, b) in enumerate((("Share capital", "50.10", "40.20"),
                                          ("Reserves and surplus", "61.30", "52.40"),
                                          ("Total", "111.40", "92.60"))):
            _put(pg, 50, 110 + 14 * i, name)
            _put(pg, 420, 110 + 14 * i, a, right=True)
            _put(pg, 510, 110 + 14 * i, b, right=True)
    assert [c.period for c in read_table(_read(build)).columns] == ["FY25", "FY24"]


def test_a_unit_far_above_a_tall_heading_is_found_and_prose_is_not():
    def build(first):
        def f(pg):
            _put(pg, 50, 40, first)
            for x, h in zip(COLS, ("March 31, 2026", "March 31, 2025", "March 31, 2024"), strict=True):
                _put(pg, x, 180, h, right=True)
            for i in range(3):
                _put(pg, 50, 200 + 14 * i, f"Item {i}")
                for x in COLS:
                    _put(pg, x, 200 + 14 * i, f"{i + 1}1.20", right=True)
        return f
    caption = "(All amounts in Indian Rupees in Lakhs, unless otherwise stated)"
    assert read_table(_read(build(caption))).unit is Unit.LAKH
    prose = "Our customers bought goods of many lakhs from us in the year and we expect more"
    assert read_table(_read(build(prose))).unit is None


# --- rows ---------------------------------------------------------------------------------------

def test_a_column_of_schedule_numbers_is_not_part_of_the_names():
    names = ("Revenue from operations", "Other income", "Finance costs", "Depreciation", "Other expenses")
    marks = ("II.1", "II.2", "II.7", "II.8", "II.9")

    def build(pg):
        for x, h in zip(COLS, ("March 31, 2026", "March 31, 2025", "March 31, 2024"), strict=True):
            _put(pg, x, 90, h, right=True)
        for i, (name, mark) in enumerate(zip(names, marks, strict=True)):
            _put(pg, 50, 110 + 14 * i, name)
            _put(pg, 215, 110 + 14 * i, mark)
            for x in COLS:
                _put(pg, x, 110 + 14 * i, f"{i + 1}1.20", right=True)
    assert [r.label for r in read_table(_read(build)).rows] == list(names)


def test_a_letter_after_one_name_stays():
    table = read_table(_page([("Total income (A)", ("11.20", "12.30")), ("Class B", ("1.20", "2.30"))],
                             heads=[(90, ("March 31, 2026", "March 31, 2025"))], cols=(420, 510)))
    assert [r.label for r in table.rows] == ["Total income (A)", "Class B"]


@pytest.mark.parametrize(("printed", "name"), [("Profit before tax (I) - (II)", "Profit before tax"),
                                               ("Total income (I)", "Total income")])
def test_workings_outside_the_brackets(printed, name):
    assert clean_label(printed) == name


BALANCE = [("Shareholders' funds", ()), ("Share capital", ("50.00", "40.00")),
           ("Reserves and surplus", ("70.00", "60.00")),
           ("Current liabilities", ()), ("Trade payables", ("30.00", "20.00"))]
ASSETS = [("Property and plant", ("90.00", "80.00")), ("Cash and cash equivalents", ("60.00", "40.00"))]
HEADS = [(90, ("March 31, 2026", "March 31, 2025"))]


@pytest.mark.parametrize("name", ["TOTAL (A+B+C)", "Total", ""])
def test_the_assets_total_with_a_working_or_with_no_name(name):
    total = ("150.00", "120.00")
    table = read_table(_page([*BALANCE, ("Total (A+B)" if name else "Total", total),
                              ("Non-current assets", ()), *ASSETS, (name, total)],
                             heads=HEADS, cols=(420, 510)))
    assert _values("total_assets", table) == {"FY26": "150.00", "FY25": "120.00"}


def test_two_equal_totals_of_a_revenue_split_are_not_total_assets():
    rows = [("Domestic", ("90.00", "80.00")), ("Exports", ("60.00", "40.00")), ("Total", ("150.00", "120.00")),
            ("Product A", ("100.00", "70.00")), ("Product B", ("50.00", "50.00")), ("Total", ("150.00", "120.00"))]
    assert _values("total_assets", read_table(_page(rows, heads=HEADS, cols=(420, 510)))) == {}


def test_other_income_counts_only_in_a_statement():
    split = [("Sale of goods", ("90.00", "80.00")), ("Other income", ("6.00", "4.00"))]
    assert _values("other_income", read_table(_page(split, heads=HEADS, cols=(420, 510)))) == {}
    statement = [*split, ("Total income", ("96.00", "84.00"))]
    assert _values("other_income", read_table(_page(statement, heads=HEADS, cols=(420, 510)))) == \
        {"FY26": "6.00", "FY25": "4.00"}


def test_the_profit_after_the_share_of_associates_is_the_profit():
    rows = [("Profit before tax", ("40.00", "30.00")), ("Profit for the year", ("30.00", "20.00")),
            ("Share of profit of associates", ("2.00", "1.00")), ("Profit for the year", ("32.00", "21.00"))]
    assert _values("pat", read_table(_page(rows, heads=HEADS, cols=(420, 510)))) == {"FY26": "32.00", "FY25": "21.00"}


def test_two_figures_over_one_heading_are_not_read():
    rows = [("Total income", ("11.87 29.44", "22.09")), ("Total expenses", ("10.10", "20.10"))]
    assert _values("total_income", read_table(_page(rows, heads=HEADS, cols=(420, 510)))).get("FY26") is None


def test_the_hundred_per_cent_of_a_common_size_table_is_not_an_amount():
    rows = [("Total income", ("100.00%", "100")), ("Total expenses", ("94.00%", "91.50"))]
    assert _values("total_income", read_table(_page(rows, heads=HEADS, cols=(420, 510)))) == {}


def test_a_balance_sheet_that_ends_above_the_next_statement():
    def heading(pg, y):
        for x, h in zip((420, 510), ("March 31, 2026", "March 31, 2025"), strict=True):
            _put(pg, x, y, h, right=True)

    def rows(pg, y, lines):
        for i, (name, figures) in enumerate(lines):
            _put(pg, 50, y + 14 * i, name)
            for x, f in zip((420, 510), figures, strict=False):
                _put(pg, x, y + 14 * i, f, right=True)

    def first(pg):
        _put(pg, 50, 50, "Statement of assets and liabilities (Rs. in lakhs)")
        heading(pg, 90)
        rows(pg, 110, [*BALANCE, ("Total", ("150.00", "120.00")), ASSETS[0]])

    def second(pg):
        rows(pg, 50, [ASSETS[1], ("Total", ("150.00", "119.99"))])
        _put(pg, 50, 110, "Statement of profit and loss (Rs. in lakhs)")
        heading(pg, 130)
        rows(pg, 150, [("Revenue from operations", ("200.00", "180.00")), ("Other income", ("6.00", "4.00")),
                       ("Total income", ("206.00", "184.00"))])

    doc = pymupdf.open()
    first(doc.new_page(width=595, height=842))
    second(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        table = page_tables([b.read_page(0), b.read_page(1)])(2)
    assert _values("cash_and_bank_balances", table) == {"FY26": "60.00", "FY25": "40.00"}
    assert _values("total_assets", table) == {"FY26": "150.00", "FY25": "119.99"}
    assert _values("total_income", table) == {"FY26": "206.00", "FY25": "184.00"}


def _years(pg, y, heads, cols=COLS):
    for x, h in zip(cols, heads, strict=True):
        _put(pg, x, y, h, right=True)


def _lines_at(pg, y, rows, cols=COLS):
    for i, (name, figures) in enumerate(rows):
        _put(pg, 50, y + 14 * i, name)
        for x, f in zip(cols, figures, strict=False):
            _put(pg, x, y + 14 * i, f, right=True)


def _book(*builders):
    doc = pymupdf.open()
    for build in builders:
        build(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return [b.read_page(i) for i in range(len(builders))]


_SUMMARY = "SUMMARY FINANCIAL INFORMATION"
SUMMARY = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 1, True)], 1, 0)


def _statement(heads, expenses):
    def build(pg):
        _put(pg, 50, 50, "Restated Statement of Profit and Loss (Rs. in lakhs)")
        _years(pg, 90, heads)
        _lines_at(pg, 110, [("Total income", ("30.50", "20.40", "10.30")), ("Total expenses", expenses)])
    return build


def test_a_heading_that_repeats_a_date_takes_the_dates_of_the_same_statement_elsewhere():
    """The figures must be the same: a column whose figure differs by a rounded digit is left out."""
    pages = _book(_statement(("30.09.2025", "31.03.2025", "31.03.2025"), ("9.10", "8.20", "7.30")),
                  _statement(("30.09.2025", "31.03.2025", "31.03.2024"), ("9.10", "8.20", "7.31")))
    found = extract_candidates(pages, SUMMARY, [SPECS["total_income"], SPECS["total_expenses"]])
    assert {c.period: str(c.value) for c in found["total_income"]} == {
        "Sep-2025": "30.50", "FY25": "20.40", "FY24": "10.30"}
    assert {c.period for c in found["total_expenses"]} == {"Sep-2025", "FY25"}


def test_a_page_that_names_neither_set_is_read_only_when_it_repeats_what_was_read():
    heads = ("March 31, 2026", "March 31, 2025", "March 31, 2024")
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 1, True),
                          Section("BASIS FOR OFFER PRICE", "BASIS FOR OFFER PRICE", 2, 2, 2, 2, True)], 1, 0)

    def table(figures):
        def build(pg):
            _put(pg, 50, 50, "Key figures (Rs. in lakhs)")
            _years(pg, 90, heads)
            _lines_at(pg, 110, [("Profit after tax", figures), ("Total income", ("30.50", "20.40", "10.30"))])
        return build
    first = table(("", "8.20", "7.30"))
    for other, periods in ((("9.10", "8.20", "7.30"), {"FY26", "FY25", "FY24"}),
                           (("9.10", "6.20", "7.30"), {"FY25", "FY24"})):
        found = extract_candidates(_book(first, table(other)), chapter, [SPECS["pat"]], statement_pages={1},
                                   neutral_pages={2})
        assert {c.period for c in found["pat"]} == periods


def test_borrowings_by_when_they_are_payable_are_not_years():
    heads = [(90, ("Sep 30, 2025", "March 31, 2025", "March 31, 2024", "March 31, 2023"))]
    cols = (300, 390, 480, 560)
    rows = [("Non-Current Borrowings", ("506.09", "-", "506.09", "506.09")),
            ("Other", ("1.10", "2.20", "3.30", "4.40"))]
    assert _values("long_term_borrowings", read_table(_page(rows, heads=heads, cols=cols))) == {}
    rows[0] = ("Non-Current Borrowings", ("506.09", "-", "402.10", "506.09"))
    assert _values("long_term_borrowings", read_table(_page(rows, heads=heads, cols=cols)))["FY24"] == "402.10"


def _amount(value, at, label="Profit for the year"):
    return Candidate(id=f"c{at}{value}", field="pat", period="FY26", value=Decimal(value), placeholder=False,
                     unit=Unit.LAKH, printed=value, page=at, bbox=(0, 0, 1, 1), quote=value, section="X", label=label)


def test_two_printings_outweigh_a_third_only_when_it_is_one_rounded_digit_away():
    kept, odd = _one_off([_amount("83.70", 1), _amount("83.70", 2), _amount("83.71", 3)])
    assert [str(c.value) for c in kept] == ["83.70", "83.70"] and [c.page for c in odd] == [3]
    for cands in ([_amount("83.70", 1), _amount("83.71", 3)],
                  [_amount("83.70", 1), _amount("83.70", 2), _amount("83.72", 3)]):
        assert _one_off(cands) == (cands, [])


# --- which statements ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "The financial information is extracted from the restated consolidated financial statements of our Company.",
    "Restated Financial Statements for the year ended March 31, 2026, 2025 and 2024 on consolidated basis",
])
def test_more_ways_to_state_the_consolidated_basis(text):
    statement = find_basis_statement([page(0, [text])], EMPTY)
    assert statement is not None and not statement.all_standalone and statement.standalone_periods == frozenset()


def test_both_sets_titled_as_restated_leave_only_the_consolidated_pages():
    pages = [page(0, ["STANDALONE STATEMENT OF ASSETS & LIABILITIES, AS RESTATED"]),
             page(1, ["STANDALONE STATEMENT OF PROFIT & LOSS, AS RESTATED"]),
             page(2, ["CONSOLIDATED STATEMENT OF ASSETS & LIABILITIES, AS RESTATED"]),
             page(3, ["CONSOLIDATED STATEMENT OF PROFIT & LOSS, AS RESTATED"]),
             page(4, ["Finance costs 1.20 1.30"]), page(5, ["Discussion of the standalone figures"])]
    statement = find_basis_statement(pages, EMPTY)
    assert statement is not None and statement.other_set == {1, 2}
    assert consolidated_pages(pages, statement) == {3, 4, 5}


def test_ratio_tables_under_the_standalone_heading_are_left_out():
    p = _lines("1. Earnings per share", "On Standalone Basis", "March 31, 2026 4.10 3", "On Consolidated Basis",
               "March 31, 2026 5.20 3", "2. Return on net worth", "March 31, 2026 11.00% 3")
    kept = " ".join(w.text for w in _without_standalone([p])[0].words)
    assert "4.10" not in kept and "5.20" in kept and "11.00%" in kept


# --- the basis chapter --------------------------------------------------------------------------

def test_a_working_column_beside_the_weights_is_not_a_figure():
    p = _lines("Return on net worth (RoNW)", "1 Financial Year ending March 31, 2026 40.00% 3 120.00",
               "2 Financial Year ending March 31, 2025 30.00% 2 60.00",
                "3 Financial Year ending March 31, 2024 20.00% 1 20.00",
               "Weighted Average 33.33%")
    rows = read_ratio_rows([p], "X")
    assert {(c.field, c.period): str(c.value) for c in rows.candidates} == {
        ("ronw_reported", "FY26"): "40.00", ("ronw_reported", "FY25"): "30.00", ("ronw_reported", "FY24"): "20.00",
        ("weighted_average_ronw", None): "33.33"}
    assert rows.weights[("ronw_reported", "FY26")] == Decimal(3)


def test_the_weighted_average_cost_of_shares_is_not_an_average_eps():
    assert _WEIGHTED_ROW.match("Weightage Average EPS 10.22")
    assert not _WEIGHTED_ROW.match("Weighted average cost of acquisition for last 18 months")


def test_a_chapter_called_basis_of_the_issue():
    s = Section("BASIS OF THE ISSUE", "BASIS OF THE ISSUE", 2, 10, 10, 12, True)
    assert SectionMap([s], 1, 0).find("BASIS FOR OFFER PRICE") is s


# --- the contents page and the cover ------------------------------------------------------------

def test_a_contents_page_called_index_with_mixed_leaders():
    lines = ["INDEX", "OUR BUSINESS…………………..144", "RISK FACTORS………….25", "THE ISSUE ........ 40",
             "GENERAL INFORMATION …… 50", "CAPITAL STRUCTURE______60"]
    entries = dict(parse_toc(lines))
    assert entries["OUR BUSINESS"] == 144 and entries["RISK FACTORS"] == 25 and entries["CAPITAL STRUCTURE"] == 60


@pytest.mark.parametrize(("field", "text", "value"), [
    ("registrar", "BOOK RUNNING LEAD MANAGER TO THE OFFER REGISTRAR TO THE OFFER ALPHA SECURITIES PRIVATE LIMITED "
                  "BETA REGISTRY LIMITED", "BETA REGISTRY LIMITED"),
    ("brlm_1", "BOOK RUNNING LEAD MANAGER TO THE OFFER REGISTRAR TO THE OFFER ALPHA SECURITIES PRIVATE LIMITED "
               "BETA REGISTRY LIMITED", "ALPHA SECURITIES PRIVATE LIMITED"),
    ("offer_open_date", "OFFER PROGRAMME OFFER OPENED ON: FEBRUARY 14, 2025", "FEBRUARY 14, 2025"),
    ("offer_close_date", "ISSUE CLOSES ON July 02,2026 (1)(2)", "July 02,2026"),
    ("peer_average_pe", "Highest 20.10 Alpha Limited Lowest 9.30 Beta Limited Average 13.57 - Notes", "13.57"),
])
def test_wordings_of_the_cover_and_the_peer_table(field, text, value):
    lines = ["Industry Peer Group P/E ratio", text] if field.startswith("peer") else [text]
    spec = SPECS[field]
    if field in ("registrar", "brlm_1"):  # the cover's own patterns, tried when no sentence names them
        spec = replace(spec, patterns=spec.fallback)
    assert value in [c.printed for c in _text_candidates(spec, page(5, lines), "X")]


def test_a_misspelt_total_assets_row():
    table = read_table(_page([("Cash", ("1.10", "2.10")), ("TOTAL ASSSETS", ("150.00", "120.00"))], heads=HEADS,
                             cols=(420, 510)))
    assert any(label_matches(SPECS["total_assets"], r) for r in table.rows)
