"""Layouts met in RHPs other than Tonbo (Atomberg, Gujarat Victory Forgings, Svatantra Microfin,
December 2026). Each test is a small synthetic page in the shape the real one has."""

import re
from decimal import Decimal

from capcheck.extract.basis import find_basis_statement
from capcheck.extract.candidates import _text_candidates, clean_label, label_matches, load_specs
from capcheck.pdf.sections import Section, SectionMap
from capcheck.pdf.tables import read_table
from tests.test_sections import page
from tests.test_tables import layout

SPECS = {s.id: s.label for s in load_specs("rhp")[1]}


def chapter(title: str, start: int, end: int) -> Section:
    key = re.sub(r"[^A-Z0-9]+", " ", title.upper()).strip()
    return Section(title, key, 2, start, start, end, True)


def test_chapter_titles_are_matched_despite_wording():
    smap = SectionMap([chapter("SUMMARY OF FINANCIAL INFORMATION", 84, 88),
                       chapter("RESTATED CONSOLIDATED SUMMARY STATEMENTS", 356, 437)], 3, 0)
    assert smap.find("SUMMARY FINANCIAL INFORMATION").start == 84
    assert smap.find("RESTATED CONSOLIDATED FINANCIAL STATEMENTS").start == 356
    assert smap.find("CAPITAL STRUCTURE") is None


def test_all_consolidated_basis_is_read_and_cited():
    text = ("Unless stated otherwise or where the context otherwise requires, the financial information and "
            "financial ratios in this Red Herring Prospectus are derived from the Restated Consolidated Summary "
            "Statements, comprising the restated consolidated summary statements of assets and liabilities.")
    pages = [page(0, ["CONTENTS"]), page(1, ["CERTAIN CONVENTIONS", text])]
    statement = find_basis_statement(pages, SectionMap([chapter("CERTAIN CONVENTIONS", 2, 2)], 1, 0))
    assert statement.standalone_periods == frozenset() and statement.page == 2
    assert "Unless stated otherwise" in statement.quote and statement.quote.endswith("Summary Statements")


def test_list_markers_and_lender_wording_match_fields():
    assert clean_label("(a) Equity share capital") == "Equity share capital"
    assert clean_label("(ii) Cash and Cash Equivalents") == "Cash and Cash Equivalents"
    assert clean_label("(i)Total outstanding dues of micro") == "Total outstanding dues of micro"
    assert clean_label("(Increase)/ decrease in inventories") == "(Increase)/ decrease in inventories"
    assert SPECS["revenue_from_operations"].match("Total Revenue from operations")
    assert SPECS["pat"].match("Restated Profit for the period/year after tax (A)")
    assert SPECS["pat"].match("Profit / (Loss) for the year")
    assert SPECS["eps_basic"].match("Basic and Diluted Earnings per equity share (in ₹)")
    assert SPECS["eps_diluted"].match("Basic and Diluted Earnings per equity share (in ₹)")
    assert not SPECS["profit_before_tax"].match("Restated (Loss) before tax for the year/period")  # pre-exceptional


HEADER = [
    (60, [("(in", 470), ("₹", 480), ("million)", 520)]),
    (80, [("For", 430), ("the", 450), ("year", 470), ("ended", 500), ("March", 535), ("31,", 550)]),
    (92, [("2026", 450), ("2025", 500), ("2024", 550)]),
]


def test_row_name_running_onto_the_next_line_is_joined():
    table = read_table(layout([*HEADER,
        (120, [("Restated", 80), ("Profit", 115), ("/", 125), ("(Loss)", 160), ("after", 190), ("tax", 210),
               ("for", 230), ("(1,488.81)", 450), ("(1,174.05)", 500), ("(1,990.80)", 550)]),
        (132, [("the", 80), ("year/period", 150)]),
        (150, [("Other", 80), ("income", 115), ("302.67", 450), ("411.41", 500), ("289.49", 550)])]))
    labels = [r.label for r in table.rows]
    assert labels == ["Restated Profit / (Loss) after tax for the year/period", "Other income"]
    assert SPECS["pat"].match(clean_label(labels[0]))
    assert table.rows[0].cells[0].value == Decimal("-1488.81")


def test_years_in_a_sentence_above_the_table_are_not_column_headings():
    # "...ended September 30, 2026 and ... March 31, 2025" printed over the first column.
    table = read_table(layout([
        (40, [("Details", 80), ("of", 100), ("KPIs", 130), ("for", 160), ("Fiscal", 300), ("2025", 400),
              ("and", 420), ("2024", 445)]),
        (72, [("For", 430), ("the", 450), ("year", 470), ("ended", 500), ("March", 535), ("31,", 550)]),
        (84, [("2026", 450), ("2025", 500), ("2024", 550)]),
        (110, [("Revenue", 80), ("from", 105), ("operations", 160), ("100.00", 450), ("90.00", 500), ("80.00", 550)]),
        (125, [("Other", 80), ("income", 115), ("1.00", 450), ("2.00", 500), ("3.00", 550)])]))
    assert [c.period for c in table.columns] == ["FY26", "FY25", "FY24"]


def test_plain_borrowings_rows_are_told_apart_by_their_heading():
    table = read_table(layout([*HEADER,
        (110, [("Total", 80), ("equity", 115), ("2,647.40", 450), ("1,861.46", 500), ("2,013.71", 550)]),
        (122, [("Non-current", 100), ("liabilities", 150)]),
        (134, [("(i)", 70), ("Borrowings", 120), ("143.40", 450), ("142.25", 500), ("164.42", 550)]),
        (146, [("Current", 80), ("liabilities", 130)]),
        (158, [("(i)", 70), ("Borrowings", 120), ("3,437.18", 450), ("2,433.03", 500), ("1,431.57", 550)])]))
    specs = {s.id: s for s in load_specs("rhp")[1]}
    long_rows = [r for r in table.rows if label_matches(specs["long_term_borrowings"], r)]
    short_rows = [r for r in table.rows if label_matches(specs["short_term_borrowings"], r)]
    assert [r.cells[0].value for r in long_rows] == [Decimal("143.40")]
    assert [r.cells[0].value for r in short_rows] == [Decimal("3437.18")]


def test_share_counts_left_open_by_a_fresh_issue_are_recorded_as_not_disclosed():
    specs = {s.id: s for s in load_specs("rhp")[1]}
    offer = page(88, ["THE OFFER", "Equity Shares outstanding prior to the Offer (as on the date of this "
                      "515,251,381 Equity Shares of face value of ₹10 each Red Herring Prospectus) Equity Shares "
                      "outstanding after the Offer [●] Equity Shares of face value of ₹10 each",
                      "which includes Employee Reservation Portion(3) Up to [●] Equity Shares of face value of ₹10"])
    capital = page(113, ["B ISSUED, SUBSCRIBED AND PAID-UP SHARE CAPITAL (BEFORE THE OFFER) 515,251,381 Equity "
                         "Shares of face value of ₹10 each 5,152,513,810"])
    [post] = _text_candidates(specs["post_offer_shares"], offer, "THE OFFER")
    assert post.placeholder and post.value is None and post.page == 89
    [staff] = _text_candidates(specs["employee_reservation_shares"], offer, "THE OFFER")
    assert staff.placeholder
    issued = [c.value for p in (offer, capital) for c in _text_candidates(specs["issued_capital_shares"], p, "S")]
    assert issued == [Decimal("515251381"), Decimal("515251381")]  # two places agree


def test_a_notes_column_is_not_read_as_a_period():
    table = read_table(layout([
        (60, [("(in", 470), ("₹", 480), ("million)", 520)]),
        (80, [("September", 300), ("March", 380), ("March", 460)]),
        (90, [("Notes", 243)]),
        (100, [("2026", 300), ("2026", 380), ("2025", 460)]),
        (120, [("Revenue", 80), ("from", 105), ("operations", 160), ("18", 240), ("10,645", 300), ("18,487", 380),
               ("13,448", 460)]),
        (132, [("Other", 80), ("income", 115), ("19", 240), ("274", 300), ("631", 380), ("242", 460)])]))
    assert [c.period for c in table.columns] == ["Sep-2026", "FY26", "FY25"]
    assert [c.value for c in table.rows[0].cells] == [Decimal("10645"), Decimal("18487"), Decimal("13448")]


def test_summary_chapter_named_with_its_basis_is_found():
    smap = SectionMap([chapter("SUMMARY OF RESTATED CONSOLIDATED FINANCIAL INFORMATION", 92, 96),
                       chapter("SUMMARY OF RESTATED STANDALONE FINANCIAL INFORMATION", 97, 99)], 3, 0)
    assert smap.find("SUMMARY FINANCIAL INFORMATION").start == 92


def test_bare_basic_and_diluted_rows_under_an_eps_heading_are_eps():
    table = read_table(layout([*HEADER,
        (110, [("Total", 80), ("income", 115), ("10,919", 450), ("8,849", 500), ("19,118", 550)]),
        (122, [("Restated", 80), ("earnings", 120), ("per", 140), ("equity", 165), ("share", 190)]),
        (134, [("Basic", 80), ("(₹)", 105), ("9.23", 450), ("6.03", 500), ("14.38", 550)]),
        (146, [("Diluted", 80), ("(in", 110), ("INR)", 130), ("9.21", 450), ("6.01", 500), ("14.36", 550)])]))
    specs = {s.id: s for s in load_specs("rhp")[1]}
    basic = [r for r in table.rows if label_matches(specs["eps_basic"], r)]
    diluted = [r for r in table.rows if label_matches(specs["eps_diluted"], r)]
    assert [r.cells[0].value for r in basic] == [Decimal("9.23")]
    assert [r.cells[0].value for r in diluted] == [Decimal("9.21")]
    assert not label_matches(specs["eps_basic"], table.rows[0])


def test_note_references_after_a_row_name_are_ignored():
    assert clean_label("(i) Borrowings 12A") == "Borrowings"
    assert clean_label("Bank balance other than (iii) above 9.3.2") == "Bank balance other than (iii) above"
    assert clean_label("Ind AS 116 adjustments") == "Ind AS 116 adjustments"
