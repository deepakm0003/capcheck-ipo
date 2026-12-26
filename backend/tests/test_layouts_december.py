"""Layouts and wordings met on the 25 prospectuses of the December held-out run. Every figure and
name is invented."""

from decimal import Decimal

import pymupdf
import pytest

from capcheck.domain.dates import DateParseError, parse_date
from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence
from capcheck.extract.basis import find_basis_statement
from capcheck.extract.candidates import _text_candidates, load_specs
from capcheck.extract.ratio_rows import read_ratio_rows
from capcheck.extract.second_printing import _cut_short, confirm_anchor_date
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap, locate_sections, parse_toc
from capcheck.pdf.tables import read_table
from tests.test_second_reading import result as _result
from tests.test_sections import page

SPECS = {s.id: s for s in load_specs()[1]}
FONT = 8
EMPTY = SectionMap([], 1, 0)


def _put(pg, x, y, text, right=False):
    if right:
        x -= pymupdf.get_text_length(text, fontsize=FONT)
    pg.insert_text((x, y), text, fontsize=FONT)


def _page(rows, heads=(), cols=(300, 390, 480, 560), title="Restated Statement (Rs. in lakhs)"):
    """rows: (label, figures) or free (x, y, text) triples under heads."""
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    _put(pg, 50, 50, title)
    for y, line in heads:
        for x, h in zip(cols, line, strict=False):
            if h:
                _put(pg, x, y, h, right=True)
    y = 110
    for label, figures in rows:
        _put(pg, 50, y, label)
        for x, f in zip(cols, figures, strict=False):
            if f:
                _put(pg, x, y, f, right=True)
        y += 14
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def _lines(*lines):
    """A page of plain text lines, each word a word of its own."""
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=595)
    for i, text in enumerate(lines):
        _put(pg, 50, 50 + 14 * i, text)
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def _found(field, text):
    return [str(c.value) if c.value is not None else c.printed
            for c in _text_candidates(SPECS[field], page(5, [text]), "X")]


# --- dates ----------------------------------------------------------------------------------

@pytest.mark.parametrize(("token", "iso"), [("19.05.2026", "2026-05-19"), ("18-05-2026", "2026-05-18"),
                                            ("08/07/2026", "2026-07-08"), ("8 July, 2026", "2026-07-08")])
def test_a_date_in_figures_is_read_day_first(token, iso):
    assert parse_date(token) == iso


@pytest.mark.parametrize("token", ["05.19.2026", "31.04.2026", "19.05/2026", "19.05.26"])
def test_a_date_in_figures_that_is_not_one_raises(token):
    with pytest.raises(DateParseError):
        parse_date(token)


@pytest.mark.parametrize(("field", "text", "iso"), [
    ("anchor_bidding_date", "ANCHOR INVESTOR BIDDING DATE; 18-05-2026 * BID/ ISSUE OPENS ON: 19.05.2026", "2026-05-18"),
    ("offer_open_date", "ANCHOR INVESTOR BIDDING DATE; 18-05-2026 * BID/ ISSUE OPENS ON: 19.05.2026", "2026-05-19"),
    ("offer_close_date", "BID/ ISSUE CLOSES ON: 21.05.2026 **^", "2026-05-21"),
    ("anchor_bidding_date", "ANCHOR INVESTOR BIDDING DATE ON (1) Tuesday, September 22, 2026", "2026-09-22"),
    ("anchor_bidding_date", "ANCHOR PORTION ISSUE OPENS/ CLOSES ON*: Wednesday, 08 July, 2026", "2026-07-08"),
    ("offer_close_date", "BID/ ISSUE CLOSES ON**: Monday, 13 July, 2026***", "2026-07-13"),
])
def test_cover_dates_in_other_forms(field, text, iso):
    assert _found(field, text) == [iso]


# --- wordings of the offer --------------------------------------------------------------------

@pytest.mark.parametrize(("field", "text", "want"), [
    ("issued_capital_shares", "Equity Shares outstanding prior to the Issue Up to 30,10,000 Equity Shares",
     ["3010000"]),
    ("post_offer_shares", "Equity Shares outstanding after the Offer Up to 1,46,30,804* Equity Shares having",
     ["14630804"]),
    ("post_offer_shares", "outstanding prior 2,20,16,000 Equity Shares of face value of ₹ 5/- each to the Issue Equity "
     "Shares outstanding after 2,99,76,000 Equity Shares of face value of ₹ 5/- each the Issue", ["29976000"]),
    ("peer_pe_lowest", "Industry P/E ratio Highest 30.53 Lowest 22 Industry Average 26.27", ["22"]),
    ("qib_portion_pct", "not more than 40% of the Net Issue comprising up to [●] Equity Shares which shall be "
     "allocated to QIBs (including Anchor Investors)", ["40"]),
    ("offer_for_sale_shares", "Fresh Issue and Offer for Sale Up to [●] Equity Shares of face value of ₹ 5/- each "
     "aggregating up to ₹ 3,000.00 million Up to 12,345,000 Equity Shares of face value", ["12345000"]),
])
def test_offer_wordings(field, text, want):
    assert _found(field, text) == want


@pytest.mark.parametrize(("field", "text"), [
    ("registrar", "Registrar to the Issue Registrar to the Issue being Acme Technologies Limited"),
    ("registrar", "BOOK RUNNING LEAD MANAGER REGISTRAR TO THE OFFER: UNICORN CAPITAL PRIVATE LIMITED"),
    ("brlm_1", "Book Running Lead Manager: BIS Bureau of Indian Standards BSE BSE Limited"),
    ("brlm_1", "Book Running Lead Manager: LLB Bachelor of Law Ltd."),
    ("cin", "SEBI Registration No: INR000003753 CIN: U67120TN1998PLC041613 ISSUE PROGRAMME"),
])
def test_a_neighbouring_entry_is_not_the_name(field, text):
    wrong = {"UNICORN CAPITAL PRIVATE LIMITED", "U67120TN1998PLC041613"}
    assert not [v for v in _found(field, text) if v in wrong or "Bureau" in v or "Bachelor" in v or "being" in v]


def test_a_longer_printed_name_is_not_a_second_printing_of_a_shorter_one():
    assert _cut_short("BIGACRE SERVICES PRIVATE LIMITED", r"SERVICES\W+PRIVATE\W+LIMITED")
    assert not _cut_short("Registrar SERVICES PRIVATE LIMITED", r"SERVICES\W+PRIVATE\W+LIMITED")


# --- tables -------------------------------------------------------------------------------------

YEARS = [(80, ("March 31, 2026", "March 31, 2025", "March 31, 2024"))]
PROFIT = [("Revenue from operations", ("800.00", "700.00", "600.00")), ("Other income", ("20.00", "10.00", "5.00")),
          ("Total income", ("820.00", "710.00", "605.00")), ("Other expenses", ("700.00", "610.00", "520.00")),
          ("Total", ("700.00", "610.00", "520.00")), ("Profit before tax", ("120.00", "100.00", "85.00"))]


def test_a_bare_total_is_total_expenses_only_when_the_profit_proves_it():
    rows = read_table(_page(PROFIT, YEARS)).rows
    assert [r.label for r in rows][4] == "Total expenses"
    wrong = [*PROFIT[:5], ("Profit before tax", ("121.00", "100.00", "85.00"))]
    assert [r.label for r in read_table(_page(wrong, YEARS)).rows][4] == "Total"


def test_two_figures_of_one_signature_line_are_not_a_column():
    rows = [*PROFIT, ("Partner Director", ("", "", "", "1"))]
    pg = _page(rows, YEARS)
    doc_cols = read_table(pg).columns
    assert [c.period for c in doc_cols] == ["FY26", "FY25", "FY24"]


def test_note_numbers_without_a_known_heading_are_not_a_column():
    cols = (280, 370, 460, 550)
    rows = [("Revenue from operations", ("16", "800.10", "700.10", "600.10")),
            ("Other income", ("17", "20.20", "10.20", "5.20")),
            ("Employee expenses", ("18", "100.10", "90.10", "80.10")),
            ("Finance costs", ("19", "30.10", "20.10", "10.10")),
            ("Depreciation", ("20", "9.10", "8.10", "7.10")), ("Other expenses", ("21", "500.10", "400.10", "300.10"))]
    table = read_table(_page(rows, [(80, ("Annexur/e", "March 31, 2026", "March 31, 2025", "March 31, 2024"))], cols))
    assert [c.period for c in table.columns] == ["FY26", "FY25", "FY24"]
    assert [c.text for c in table.rows[0].cells] == ["800.10", "700.10", "600.10"]


def test_a_heading_with_the_face_value_names_the_eps_rows_below():
    rows = [*PROFIT, ("Restated Earnings per equity share (face value in rupees)", ("2", "", "")),
            ("Basic (INR)", ("5.58", "2.88", "1.10")), ("Diluted (INR)", ("5.48", "2.83", "1.09"))]
    got = {r.label: r.context for r in read_table(_page(rows, YEARS)).rows}
    assert got["Basic (INR)"] == got["Diluted (INR)"] == "eps"


def test_a_date_broken_over_two_lines_is_read_as_one():
    heads = [(80, ("31/03/202", "31/03/202", "31/03/202")), (90, ("6", "5", "4"))]
    assert [c.period for c in read_table(_page(PROFIT, heads)).columns] == ["FY26", "FY25", "FY24"]


# --- ratios by date ---------------------------------------------------------------------------------

def test_ratios_are_read_line_by_line_in_many_date_forms():
    pg = _lines("1. Basic and Diluted Earnings per share (EPS)", "1 March 31, 2026 5.10 5.00 3",
                "2 31.03.2025 4.10 4.00 2",
                "3 2023-24 3.10 3.00 1", "Weighted average 4.43 4.33",
                "2. Return on Net Worth (RoNW)", "Financial Year 2025-2026 20.10% 3", "Financial Year 2024-2025 NA 2",
                "Financial Year 2023-2024 10.10% 1")
    got = {(c.field, c.period): c.value for c in read_ratio_rows([pg], "BASIS FOR OFFER PRICE").candidates}
    assert got[("eps_basic", "FY26")] == Decimal("5.10") and got[("eps_diluted", "FY24")] == Decimal("3.00")
    assert got[("eps_basic", "FY25")] == Decimal("4.10")
    assert got[("weighted_average_eps_basic", None)] == Decimal("4.43")
    assert got[("ronw_reported", "FY26")] == Decimal("20.10")
    assert ("ronw_reported", "FY25") not in got  # printed NA: its weight is never the value


# --- chapters ---------------------------------------------------------------------------------------

def test_a_part_with_a_page_number_and_no_leader_is_an_entry_of_its_own():
    entries = parse_toc(["OUR GROUP COMPANY ........ 168", "DIVIDEND POLICY ........ 171",
                         "SECTION V – FINANCIAL INFORMATION 172", "RESTATED FINANCIAL STATEMENTS ........ 172"])
    assert entries[2:] == [("SECTION V – FINANCIAL INFORMATION", 172), ("RESTATED FINANCIAL STATEMENTS", 172)]


def test_the_page_that_opens_with_the_heading_comes_before_one_that_mentions_it():
    toc = page(0, ["TABLE OF CONTENTS", "THE ISSUE ........ 2", "CAPITAL STRUCTURE ........ 5",
                   "OUR BUSINESS ........ 7"])
    pages = [toc]
    for i in range(1, 10):
        body = {2: ["THE ISSUE", "x"], 5: ["This page names the", "chapter Capital Structure near its top"],
                6: ["CAPITAL STRUCTURE", "x"], 7: ["OUR BUSINESS", "x"]}.get(i, ["text"])
        pages.append(page(i, [*body, str(i)], printed=i))
    found = {s.key: s.start for s in locate_sections(pages).sections}
    assert found["CAPITAL STRUCTURE"] == 7


# --- basis -------------------------------------------------------------------------------------------

NONE = "Our Company does not have any holding, subsidiary or associate company."


def test_no_subsidiary_needs_statements_that_are_not_titled_consolidated():
    own = page(1, ["RESTATED STATEMENT OF ASSETS AND LIABILITIES", "Particulars"])
    assert find_basis_statement([page(0, [NONE.replace(" or associate", "")])], EMPTY) is None
    found = find_basis_statement([page(0, [NONE]), own], EMPTY)
    assert found is not None and found.all_standalone
    group = page(2, ["RESTATED CONSOLIDATED STATEMENT OF PROFIT AND LOSS"])
    assert find_basis_statement([page(0, [NONE.replace(" or associate", "")]), own, group], EMPTY) is None


def test_the_years_shown_standalone_are_named_in_a_sentence():
    text = ("Our restated financial information for Fiscals 2025 and 2024 has been prepared on a standalone basis.")
    found = find_basis_statement([page(0, [text])], EMPTY)
    assert found is not None and found.standalone_periods == {"FY25", "FY24"}


def test_statements_printed_twice_leave_the_standalone_set_aside():
    pages = [page(0, ["Contents"]), page(1, ["RESTATED CONSOLIDATED STATEMENT OF PROFIT AND LOSS"]),
             page(2, ["RESTATED STANDALONE STATEMENT OF PROFIT AND LOSS"])]
    found = find_basis_statement(pages, EMPTY)
    assert found is not None and found.other_set == {3} and not found.standalone_periods


def test_units_used_here_are_the_ones_the_reader_knows():
    assert read_table(_page(PROFIT, YEARS)).unit is Unit.LAKH


# --- Layouts met on the second set of unseen prospectuses (25 December) ----------------------------------

def _table(*rows, heads=(), cols=(300, 390, 480, 560)):
    return read_table(_page(rows, heads, cols))


def test_the_definition_names_each_statement_with_its_basis_and_periods():
    text = ("The Restated Financial Statements comprise the Restated Consolidated Statement of Assets and Liabilities "
            "for the period/year ended September 30, 2025, March 31, 2025, March 31, 2024 and Restated Standalone "
            "Statement of Assets and Liabilities for the period/year ended March 31, 2023")
    b = find_basis_statement([page(1, [text])], EMPTY)
    assert b.standalone_periods == {"FY23"} and not b.all_standalone
    both = text.replace("March 31, 2023", "March 31, 2024")  # one year listed under both: not decided here
    assert find_basis_statement([page(1, [both])], EMPTY) is None


def test_two_columns_under_each_date_take_the_outer_one():
    cols = (250, 300, 370, 420, 490, 540)
    rows = [(f"Item {chr(65 + i)}", ("", f"{9 - i},151.20", "", f"{i},{i}52.40", "", f"{i}03.75"))
            for i in range(1, 7)]
    rows += [(name, ("105.10", "", "96.20", "", "87.30", "")) for name in ("Current tax", "Deferred tax")]
    t = _table(*rows, heads=[(90, ("", "31,2026", "", "31,2025", "", "31,2024")),
                             (80, ("", "March", "", "March", "", "March"))], cols=cols)
    assert [c.period for c in t.columns] == [None, "FY26", None, "FY25", None, "FY24"]


def test_a_figure_broken_before_its_last_decimal_is_one_figure():
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    for x, h in ((300, "March 31, 2025"), (390, "March 31, 2024")):
        _put(pg, x, 90, h, right=True)
    _put(pg, 300, 110, "100.00", right=True)
    _put(pg, 390, 110, "100.00", right=True)
    _put(pg, 50, 110, "Share Capital")
    _put(pg, 300, 124.4, "2,464.9", right=True)  # the first piece, the other figure and the name:
    _put(pg, 390, 130, "508.53", right=True)      # three heights, half a line apart
    _put(pg, 50, 135.6, "Reserves and Surplus")
    _put(pg, 300, 135.6, "2", right=True)
    _put(pg, 50, 160, "Long-term borrowings")
    _put(pg, 300, 160, "456.43", right=True)
    _put(pg, 390, 160, "390.62", right=True)
    with PyMuPDFBackend(doc.tobytes()) as b:
        pages = b.read_page(0)
    t = read_table(pages)
    row = next(r for r in t.rows if r.label == "Reserves and Surplus")
    assert [(c.text, c.value) for c in row.cells] == [("2,464.92", Decimal("2464.92")), ("508.53", Decimal("508.53"))]


@pytest.mark.parametrize(("opens", "anchor", "ok"), [
    ("2023-12-13", "2023-12-12", True),
    ("2026-01-05", "2026-01-02", True),  # Friday before a Monday
    ("2026-01-27", "2026-01-23", False),  # a holiday between: a person looks
])
def test_the_anchor_date_follows_the_documents_own_rule(opens, anchor, ok):
    o = _result("offer_open_date", opens, failed=())
    o.confidence = Confidence.GREEN
    a = _result("anchor_bidding_date", anchor)
    rule = page(2, ["Anchor Investor Bidding Date shall be one Working Day prior to the Bid/Offer Opening Date"])
    assert confirm_anchor_date([o, a], [page(1, ["Cover"])]) == 0  # the rule must be printed
    assert confirm_anchor_date([o, a], [rule]) == int(ok) and (a.confidence is Confidence.GREEN) is ok


def test_the_company_secretary_is_the_issuers_own_contact():
    spec = SPECS["cin"]
    own = ("Contact Person: Asha Rao, Company Secretary and Compliance Officer "
           "Corporate Identity Number: U12345KA2003PLC012345")
    other = own.replace("Asha Rao, Company Secretary and Compliance Officer", "Asha Rao")
    assert _text_candidates(spec, page(1, [own]), "") and not _text_candidates(spec, page(1, [other]), "")


def test_a_unit_on_the_second_line_of_a_row_belongs_to_the_row():
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    cols = (220, 310, 400, 490)
    for x, h in zip(cols, ("June 30, 2026", "March 31, 2026", "March 31, 2025", "March 31, 2024"), strict=True):
        _put(pg, x, 90, h, right=True)
    for y, name, figures in ((110, "Total Income", ("7,924.10", "369.42", "", "")),
                             (120, "(Rs. in Lakhs)", ("", "", "394.03", "40.07")),
                             (134, "EBITDA (Rs. in Lakhs)", ("865.94", "662.79", "147.28", "868.91")),
                             (148, "PAT (Rs. in Lakhs)", ("348.74", "791.12", "511.83", "378.48"))):
        _put(pg, 50, y, name)
        for x, f in zip(cols, figures, strict=True):
            if f:
                _put(pg, x, y, f, right=True)
    with PyMuPDFBackend(doc.tobytes()) as b:
        t = read_table(b.read_page(0))
    row = t.rows[0]
    assert row.label == "Total Income (Rs. in Lakhs)" and row.unit is Unit.LAKH
    assert [c.text for c in row.cells] == ["7,924.10", "369.42", "394.03", "40.07"]
