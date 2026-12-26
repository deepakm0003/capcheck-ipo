"""Layouts and wordings met on the ten SME prospectuses of the fifth held-out run (26 December 2026).
Every figure and name is invented."""

from decimal import Decimal

import pymupdf
import pytest

from capcheck.domain.records import Confidence
from capcheck.extract.basis import (
    _on_each_basis,
    _spanning_labels,
    consolidated_statements,
    find_basis_statement,
    untitled_statements,
)
from capcheck.extract.basis_tables import read_date_tables
from capcheck.extract.candidates import _text_candidates, clean_label, extract_candidates, label_matches, load_specs
from capcheck.extract.ratio_rows import read_ratio_rows
from capcheck.extract.two_sets import drop_other_accounts, second_set
from capcheck.extract.verify import verify
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import Section, SectionMap
from capcheck.pdf.tables import read_table
from tests.test_layouts_december import FONT, _lines, _page, _put
from tests.test_sections import page

SPECS = {s.id: s for s in load_specs()[1]}
EMPTY = SectionMap([], 1, 0)
COLS = (330, 420, 510)
HEADS = ("March 31, 2026", "March 31, 2025", "March 31, 2024")
_SUMMARY = "SUMMARY OF FINANCIAL INFORMATION"


def _book(*builders):
    doc = pymupdf.open()
    for build in builders:
        build(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return [b.read_page(i) for i in range(len(builders))]


def _statement(title, rows, heads=HEADS):
    """A page with a title, a unit, year headings and rows of (name, figures)."""
    def build(pg):
        _put(pg, 50, 40, title)
        _put(pg, 50, 56, "(Rs. in lakhs)")
        for x, h in zip(COLS, heads, strict=False):
            _put(pg, x, 90, h, right=True)
        for i, (name, figures) in enumerate(rows):
            _put(pg, 50, 110 + 14 * i, name)
            for x, f in zip(COLS, figures, strict=False):
                _put(pg, x, 110 + 14 * i, f, right=True)
    return build


# --- two sets of accounts -----------------------------------------------------------------------

_ALONE = _statement("Restated Statement of Profit and Loss",
                    [("Revenue from operations", ("90.10", "80.10", "70.10")),
                     ("Other income", ("4.10", "3.10", "2.10")),
                     ("Finance costs", ("6.10", "5.10", "4.10")), ("Profit after tax", ("9.10", "8.10", "7.10"))])
_GROUP = _statement("Restated Consolidated Statement of Profit and Loss",
                    [("Revenue from operations", ("120.50", "110.50")), ("Other income", ("5.50", "4.50")),
                     ("Finance costs", ("8.50", "7.50")), ("Profit after tax", ("14.50", "12.50"))], HEADS[:2])


def _second(*pages):
    tables = {p.number: read_table(p) for p in pages}
    specs = [SPECS[f] for f in ("revenue_from_operations", "other_income", "finance_costs", "pat")]
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 1, True)], 1, 0)
    found = extract_candidates(pages, chapter, specs)
    return second_set(pages, specs, found, tables.get)[0]


def test_an_untitled_set_that_contradicts_the_consolidated_one_is_another_set():
    pages = _book(_ALONE, _GROUP)
    assert untitled_statements(pages) == {1} and consolidated_statements(pages) == {2}
    assert _second(*pages) == {1}


def test_an_untitled_printing_with_the_same_figures_is_not_another_set():
    same = _statement("Restated Statement of Profit and Loss",
                      [("Revenue from operations", ("120.50", "110.50")), ("Other income", ("5.50", "4.50")),
                       ("Finance costs", ("8.50", "7.50")), ("Profit after tax", ("14.50", "12.50"))], HEADS[:2])
    assert _second(*_book(same, _GROUP)) == frozenset()


_EACH = ("have been derived from our Restated Financial Statements on Consolidated basis for the period ended "
         "December 31, 2025 and for the Financial Year ended March 31, 2025 and Restated Financial Statement on "
         "Standalone Basis for the Financial Years ended March 31, 2025, March 31, 2024 and March 31, 2023 in "
         "accordance with")


def test_a_sentence_that_gives_the_periods_of_each_set():
    pages = [page(0, [_EACH]), page(1, ["Restated Statement of Assets and Liabilities"]),
             page(2, ["Restated Consolidated Statement of Assets and Liabilities"])]
    statement = _on_each_basis(pages, pages)
    assert statement.standalone_periods == {"FY24", "FY23"} and statement.other_set == {2}


def test_years_only_the_standalone_set_covers_come_from_it_and_the_others_do_not():
    pages = _book(_GROUP, _ALONE)
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 2, True)], 1, 0)
    # the consolidated page, then a page of the standalone set that follows it and so was taken for the group's
    for group in ({1}, {1, 2}):
        found = extract_candidates(pages, chapter, [SPECS["pat"]], statement_pages=group, alone_periods={"FY24"})
        assert {(c.period, str(c.value)) for c in found["pat"]} == {
            ("FY26", "14.50"), ("FY25", "12.50"), ("FY24", "7.10")}


def test_a_page_that_repeats_only_the_standalone_years_gives_nothing_for_the_others():
    pages = _book(_GROUP, _ALONE, _ALONE)
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 2, True),
                          Section("BASIS FOR OFFER PRICE", "BASIS FOR OFFER PRICE", 2, 3, 3, 3, True)], 1, 0)
    found = extract_candidates(pages, chapter, [SPECS["pat"]], statement_pages={1}, neutral_pages={3},
                               alone_periods={"FY24"})
    assert {str(c.value) for c in found["pat"] if c.period in ("FY26", "FY25")} == {"14.50", "12.50"}


def test_a_pro_forma_page_gives_no_amount_the_statements_do_not_print():
    own = [("Equity share capital", ("10.00", "9.00")), ("Long term borrowings", ("20.00", "19.00")),
           ("Short term borrowings", ("30.00", "29.00"))]
    other = [("Equity share capital", ("15.00", "14.00")), ("Long term borrowings", ("45.00", "44.00")),
             ("Short term borrowings", ("75.00", "74.00")), ("Cash and cash equivalents", ("7.77", "6.66"))]
    specs = [SPECS[f] for f in ("equity_share_capital", "long_term_borrowings", "short_term_borrowings",
                                "cash_and_bank_balances")]
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 2, True)], 1, 0)

    def cash(rows):
        pages = _book(_statement("Restated Statement of Assets and Liabilities", own, HEADS[:2]),
                      _statement("Balance Sheet", rows, HEADS[:2]))
        tables = {p.number: read_table(p) for p in pages}
        found = extract_candidates(pages, chapter, specs)
        assert found["cash_and_bank_balances"]
        return drop_other_accounts(found, specs, tables.get)["cash_and_bank_balances"]
    assert cash(other) == []
    assert [str(c.value) for c in cash([*own, other[-1]])] == ["7.77", "6.66"]


@pytest.mark.parametrize(("centres", "alone"), [((338, 478), {"FY24"}), ((298, 433), {"FY25", "FY24"}),
                                                 ((360, 420), None)])
def test_a_basis_named_over_a_group_of_columns(centres, alone):
    """Each label is centred over its columns; one that fits no split says nothing."""
    def middle(pg, x, y, text):
        _put(pg, x - pymupdf.get_text_length(text, fontsize=FONT) / 2, y, text)

    def build(pg):
        _put(pg, 50, 40, "Key indicators (Rs. in lakhs)")
        for x, h in zip((298, 388, 478), ("31-03-2026", "31-03-2025", "31-03-2024"), strict=True):
            middle(pg, x, 90, h)
        for x, label in zip(centres, ("Consolidated", "Standalone"), strict=True):
            middle(pg, x, 76, label)
        for i, (name, *figures) in enumerate((("Profit after tax", "9.10", "8.10", "7.10"),
                                              ("Finance costs", "6.10", "5.10", "4.10"))):
            _put(pg, 50, 120 + 14 * i, name)
            for x, f in zip((320, 410, 500), figures, strict=True):
                _put(pg, x, 120 + 14 * i, f, right=True)
    assert _spanning_labels(_book(build)[0]) == alone


def test_the_definition_of_the_restated_statements_names_the_basis():
    text = ("Restated Financial Statements The Restated Consolidated Financial Statements of our Company for the "
            "period ended December 31, 2025 and for the financial years ended March 31, 2025 and 2024")
    statement = find_basis_statement([page(0, [text])], EMPTY)
    assert statement is not None and not statement.standalone_periods and not statement.all_standalone
    both = find_basis_statement([page(0, [text + " and the restated standalone financial statements for 2023"])], EMPTY)
    assert both is None or both.quote != statement.quote


# --- headings and rows --------------------------------------------------------------------------

def test_a_date_cut_after_the_day():
    def build(pg):
        _put(pg, 50, 40, "Restated Statement of Profit and Loss (Rs. in lakhs)")
        for x, year in zip(COLS, ("2026", "2025", "2024"), strict=True):
            _put(pg, x, 78, "31-", right=True)
            _put(pg, x, 90, f"03-{year}", right=True)
        for i, (name, *figures) in enumerate((("Other income", "9.10", "8.10", "7.10"),
                                              ("Finance costs", "6.10", "5.10", "4.10"))):
            _put(pg, 50, 110 + 14 * i, name)
            for x, f in zip(COLS, figures, strict=True):
                _put(pg, x, 110 + 14 * i, f, right=True)
    assert [c.period for c in read_table(_book(build)[0]).columns] == ["FY26", "FY25", "FY24"]


def _split(second, figures, first="Depreciation and"):
    def build(pg):
        _put(pg, 50, 40, "Restated Statement of Profit and Loss (Rs. in lakhs)")
        for x, h in zip(COLS, HEADS, strict=True):
            _put(pg, x, 90, h, right=True)
        _put(pg, 50, 110, "Other income")
        for x, f in zip(COLS, ("1.10", "1.20", "1.30"), strict=True):
            _put(pg, x, 110, f, right=True)
        _put(pg, 50, 130, first)
        _put(pg, COLS[0], 130, "13.40", right=True)
        _put(pg, 50, 139, second)
        for x, f in zip(COLS, figures, strict=True):
            if f:
                _put(pg, x, 139, f, right=True)
        _put(pg, 50, 165, "Other expenses")
        for x, f in zip(COLS, ("2.10", "2.20", "2.30"), strict=True):
            _put(pg, x, 165, f, right=True)
    return {r.label: [str(c.value) for c in r.cells] for r in read_table(_book(build)[0]).rows}


def test_a_row_whose_first_figure_is_set_higher_than_the_rest():
    rows = _split("amortisation expense X", (None, "12.50", "11.60"))
    assert rows["Depreciation and amortisation expense"] == ["13.40", "12.50", "11.60"]


def test_two_rows_that_fill_the_same_column_stay_two_rows():
    rows = _split("amortisation expense X", ("9.90", "12.50", "11.60"))
    assert ["13.40", "12.50", "11.60"] not in rows.values()
    assert ["9.90", "12.50", "11.60"] in rows.values()


def test_a_net_profit_and_a_list_marker_with_a_space():
    assert label_matches(SPECS["pat"], _row("Net Profit after tax"))
    assert clean_label("(c ) Cash and Cash equivalents") == "Cash and Cash equivalents"


def _row(label):
    table = _page([(label, ("1.10", "1.20")), ("Other income", ("2.10", "2.20"))], heads=[(90, HEADS[:2])], cols=COLS)
    return table and next(r for r in read_table(table).rows if r.label == label)


# --- ratios -------------------------------------------------------------------------------------

def test_the_last_day_of_a_range_names_the_period():
    rows = read_ratio_rows([_lines("Return on net worth (RoNW)", "Year ended March 31, 2026 15.10% 3",
                                   "For the period April 01, 2026 to May 21, 2026 40.70%",
                                   "Net Asset Value (NAV) per share",
                                   "Net Asset Value (pre-issue) for the period 22nd May 2026 to December 31, 2026 "
                                   "16.60",
                                   "Net Asset Value per Equity Shares as at March 31, 2026 19.90")], "X")
    assert {(c.field, c.period): str(c.value) for c in rows.candidates} == {
        ("ronw_reported", "FY26"): "15.10", ("ronw_reported", "May-2026"): "40.70",
        ("nav_per_share", "Dec-2026"): "16.60", ("nav_per_share", "FY26"): "19.90"}


def test_only_the_half_after_the_bonus_issue_is_read():
    def build(pg):
        _put(pg, 50, 50, "Basic and Diluted Earnings per Share (EPS)")
        _put(pg, 250, 80, "Pre-Bonus")
        _put(pg, 420, 80, "Post-Bonus")
        for x, h in ((50, "Period"), (230, "Basic EPS"), (320, "Weight"), (410, "Basic EPS"), (500, "Weight")):
            _put(pg, x, 100, h)
        for i, (name, a, b, w) in enumerate((("Fiscal 2026", "8407.42", "6.27", "3"),
                                             ("Fiscal 2025", "4385.56", "3.27", "2"),
                                             ("Fiscal 2024", "2031.18", "1.51", "1"),
                                             ("Weighted Average", "6004.09", "4.48", ""))):
            y = 120 + 14 * i
            for x, t in ((50, name), (232, a), (325, w), (412, b), (505, w)):
                if t:
                    _put(pg, x, y, t)
    values = {(c.field, c.period): str(c.value) for c in read_date_tables(_book(build)[0])[0]}
    assert values and not {"8407.42", "4385.56", "2031.18", "6004.09"} & set(values.values())
    assert values.get(("weighted_average_eps_basic", None), "4.48") == "4.48"


# --- wordings -----------------------------------------------------------------------------------

@pytest.mark.parametrize(("field", "text", "value"), [
    ("qib_portion_pct", "not more than 50.00% of the Net Issue shall be available for allocation on a proportionate "
                        "basis to Qualified Institutional Buyers", "50.00%"),
    ("qib_portion_pct", "not more than 50 % of the Net Issue shall be allocated on a proportionate basis to Qualified "
                        "Institutional Buyers", "50 %"),
    ("peer_pe_highest", "Highest = 23.50", "23.50"),
    ("peer_pe_lowest", "Lowest= 15.90", "15.90"),
    ("peer_average_pe", "Average = 19.70", "19.70"),
    ("peer_pe_lowest", "Lowest -49.10", "-49.10"),
    ("peer_average_pe", "Average -7.80", "-7.80"),
])
def test_wordings(field, text, value):
    lines = ["Industry Peer Group P/E ratio", text] if field.startswith("peer") else [text]
    got = [c.printed.replace(" ", "") for c in _text_candidates(SPECS[field], page(5, lines), "X")]
    assert value.replace(" ", "").rstrip("%") in [g.rstrip("%") for g in got]


def test_two_printings_one_rounded_digit_apart_go_to_a_person():
    chapter = SectionMap([Section(_SUMMARY, _SUMMARY, 2, 1, 1, 1, True),
                          Section("BASIS FOR OFFER PRICE", "BASIS FOR OFFER PRICE", 2, 2, 2, 2, True)], 1, 0)

    def result(second):
        other = ("Other income", ("1.10", "1.20"))
        pages = _book(_statement("Restated Statement of Profit and Loss",
                                 [("Profit after tax", ("52.85", "41.10")), other], HEADS[:2]),
                      _statement("Key figures", [("Profit after tax", (second, "41.10")), other], HEADS[:2]))
        found = extract_candidates(pages, chapter, [SPECS["pat"]])
        return next(r for r in verify([SPECS["pat"]], found, pages) if r.period == "FY26")
    near, far = result("52.84"), result("52.80")
    assert near.confidence is Confidence.AMBER and near.value == Decimal("52.85")
    assert far.confidence is Confidence.RED
