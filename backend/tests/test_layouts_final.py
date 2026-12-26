"""Wordings and layouts met on the third set of 18 prospectuses, held out once on 26 December 2026.
Every figure and name is invented."""

from decimal import Decimal

import pymupdf
import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence
from capcheck.extract.basis import find_basis_statement
from capcheck.extract.basis_tables import _DATE_ROW
from capcheck.extract.candidates import Candidate, _text_candidates, clean_label, load_specs, page_tables
from capcheck.extract.verify import _rounding, verify
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap
from tests.test_sections import page

SPECS = {s.id: s for s in load_specs()[1]}
EMPTY = SectionMap([], 1, 0)


def _read(field, *lines):
    return [c.printed for c in _text_candidates(SPECS[field], page(1, list(lines)), "")]


def test_restated_statements_defined_as_the_consolidated_ones():
    text = ("Restated Financial The Restated Financial statements of our Company, which comprises the restated "
            "consolidated Statements financial statement of Assets and Liabilities for the period ended on "
            "September 30, 2025 and the restated consolidated statements of profit and loss")
    found = find_basis_statement([page(1, [text])], EMPTY)
    assert found is not None and found.covers("FY25") and not found.all_standalone
    mixed = text + " and the restated standalone statement of cash flows"
    assert find_basis_statement([page(1, [mixed])], EMPTY) is None


def test_consolidated_for_the_years_named_and_unknown_for_the_rest():
    found = find_basis_statement([page(1, [
        "The Restated Financial Information has been prepared basis the Audited Consolidated Financial Statements "
        "of the Group as at and for the year ended March 31, 2026 and March 31, 2025 and Audited Special Purpose "
        "Combined Financial Statements of the Group as at and for the year ended March 31, 2024"])], EMPTY)
    assert found is not None
    assert [found.covers(p) for p in ("FY26", "FY25", "FY24")] == [True, True, False]


@pytest.mark.parametrize("field, line, value", [
    ("anchor_bidding_date", "Anchor Bid Issue Period(1): September 29, 2026", "September 29, 2026"),
    ("anchor_bidding_date", "Anchor Offer Opens/Closes on: September 16, 2026*", "September 16, 2026"),
    ("anchor_bidding_date", "Anchor Bid opens on: August 03, 2026*", "August 03, 2026"),
    ("anchor_bidding_date", "ANCHOR INVESTOR OFFER PERIOD Friday, December 5, 2025", "December 5, 2025"),
    ("fresh_issue_shares", "Issue of Equity Shares by our Company 22,58,400 Equity Shares of face value", "22,58,400"),
    ("offer_for_sale_shares", "Offer for Sale by the Promoter Selling Upto 3,48,000 Equity Shares having", "3,48,000"),
])
def test_wordings_of_the_cover_and_the_offer_table(field, line, value):
    assert value in _read(field, line)


@pytest.mark.parametrize("field, line, value", [
    ("peer_pe_lowest", "Lowest (ReNew Example Plc)* 44.84", "44.84"),
    ("peer_pe_highest", "Highest – Example Mills Limited 41.84", "41.84"),
    ("peer_average_pe", "Average 77.81 4. Average Return on Net Worth", "77.81"),
])
def test_peer_pe_rows_that_name_the_peer(field, line, value):
    assert value in _read(field, "Industry P/E ratio", line)


def test_row_names_with_a_two_part_marker_or_a_prior_period_note():
    assert SPECS["other_equity"].label.match(clean_label("(bi) Reserves and surplus"))
    assert SPECS["profit_before_tax"].label.match("Profit before tax and prior period adjustments")
    assert clean_label("(EBITDA) margin").startswith("(EBITDA)")  # a word in brackets is no marker


def test_a_date_row_without_a_space_before_the_year():
    assert _DATE_ROW.match("As at March 31,2025(2)")["year"] == "2025"


def _sheet(pg, title, rows):
    def put(x, y, text, right=False):
        pg.insert_text((x - pymupdf.get_text_length(text, fontsize=8) if right else x, y), text, fontsize=8)

    for i, line in enumerate(title):
        put(50, 40 + 12 * i, line)
    put(50, 90, "Particulars")
    for x, h in zip((330, 420, 510), ("March 31, 2026", "March 31, 2025", "March 31, 2024"), strict=True):
        put(x, 90, h, right=True)
    for i, (name, figures) in enumerate(rows):
        put(50, 110 + 14 * i, name)
        for x, f in zip((330, 420, 510), figures, strict=True):
            put(x, 110 + 14 * i, f, right=True)


@pytest.mark.parametrize("second_title, unit", [((), Unit.THOUSAND), (("Statement of cash flows",), None)])
def test_a_statement_that_runs_on_keeps_its_unit(second_title, unit):
    doc = pymupdf.open()
    _sheet(doc.new_page(width=595, height=842), ("Statement of assets and liabilities", "(Rs. in thousands)"),
           [("(a) Share capital", ("1,000", "1,000", "1,000")), ("Total", ("7,205", "3,671", "1,355"))])
    _sheet(doc.new_page(width=595, height=842), second_title,
           [("(c) Cash and bank balances", ("4,373", "2,370", "2,814")), ("TOTAL (A+B)", ("7,205", "3,671", "1,355"))])
    with PyMuPDFBackend(doc.tobytes()) as b:
        table = page_tables([b.read_page(0), b.read_page(1)])(2)
    assert table.unit is unit


def test_whole_number_statements_may_be_one_out_but_two_decimal_ones_may_not():
    thousand = [(Decimal(v), Unit.THOUSAND) for v in ("1314065", "1313090", "976")]
    lakh = [(Decimal(v), Unit.LAKH) for v in ("101.00", "100.00", "2.00")]
    assert _rounding(thousand) == 1 and _rounding(lakh) == Decimal("0.02")
    assert _rounding([(Decimal(5), Unit.COUNT), (Decimal(4), Unit.COUNT)]) == Decimal("0.01")  # counts are exact


@pytest.mark.parametrize("beside, value, tier", [("[●]", None, Confidence.RED), (None, 17500000, Confidence.AMBER)])
def test_up_to_is_a_ceiling_and_not_the_share_count(beside, value, tier):
    lines = ["Paid-up Share Capital after the Issue Up to 1,75,00,000 Equity Shares of face value"]
    if beside:
        lines.append(f"Equity Shares outstanding after the Issue Up to {beside} Equity Shares having face value")
    pages = [page(1, lines)]
    spec = SPECS["post_offer_shares"]
    found: list[Candidate] = _text_candidates(spec, pages[0], "THE OFFER")
    result, = verify([spec], {spec.id: found}, pages)
    assert result.value == value and result.confidence is tier
