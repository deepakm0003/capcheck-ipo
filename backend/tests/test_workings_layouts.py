"""Layouts first met in Carlsberg India's RHP (held out once on 19 December 2026, then a development
document): a row's own roman number after its name ("Total income (I)"), workings that state their
result ("(V - VI = VII)"), a name on the line above its working, lower-case roman serials
("i. Borrowings"), a month broken across two lines of a narrow column, and an offer structure table
whose three columns read line by line as one sentence."""
from __future__ import annotations

from decimal import Decimal

import pymupdf

from capcheck.extract.basis import find_basis_statement
from capcheck.extract.basis_tables import read_date_tables
from capcheck.extract.candidates import _text_candidates, clean_label, label_matches, load_specs
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap
from capcheck.pdf.tables import Row, read_table
from tests.test_sections import page

FONT = 8
SPECS = {s.id: s for s in load_specs("rhp")[1]}


def _put(pg: pymupdf.Page, x: float, y: float, text: str, right: bool = False) -> None:
    if right:
        x -= pymupdf.get_text_length(text, fontsize=FONT)
    pg.insert_text((x, y), text, fontsize=FONT)


def _page(build):
    doc = pymupdf.open()
    build(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def test_a_rows_own_number_and_workings_with_a_result_are_not_part_of_the_name():
    assert clean_label("Total income (I)") == "Total income"
    assert clean_label("Total expenses (II)") == "Total expenses"
    assert clean_label("Restated profit before tax (V - VI = VII)") == "Restated profit before tax"
    assert clean_label("Restated profit for the period/year (VII + VIII = IX)") == \
        "Restated profit for the period/year"
    assert clean_label("EBITDA (5) ₹ millions") == "EBITDA"
    assert clean_label("Equity (including reserves)") == "Equity (including reserves)"


def test_lower_case_roman_serials_keep_the_rows_heading():
    row = Row("i. Borrowings", None, [], 0.0, context="current")
    assert label_matches(SPECS["short_term_borrowings"], row)
    assert not label_matches(SPECS["long_term_borrowings"], row)
    assert clean_label("ii.Other financial liabilities") == "Other financial liabilities"


def _statement(pg: pymupdf.Page) -> None:
    for x, year in ((400, "2026"), (480, "2025")):
        _put(pg, x, 100, f"March 31, {year}", right=True)
    _put(pg, 60, 130, "Total income (I)")
    _put(pg, 60, 145, "Total expenses (II)")
    _put(pg, 60, 160, "Restated profit before exceptional item and tax")
    _put(pg, 60, 172, "(III + IV = V)")
    for y, a, b in ((130, "900.00", "800.00"), (145, "700.00", "650.00"), (172, "200.00", "150.00")):
        _put(pg, 400, y, a, right=True)
        _put(pg, 480, y, b, right=True)


def test_a_name_on_the_line_above_its_working_is_joined_to_the_figures():
    table = read_table(_page(_statement))
    row = table.rows[-1]
    assert clean_label(row.label) == "Restated profit before exceptional item and tax"
    assert label_matches(SPECS["profit_before_exceptional_items_and_tax"], row)
    assert [c.value for c in row.cells] == [Decimal("200.00"), Decimal("150.00")]


def _broken_months(pg: pymupdf.Page) -> None:
    _put(pg, 270, 76, "periods ended")
    _put(pg, 430, 76, "As at and for the Fiscal")
    for x, year in ((310, "2026"), (360, "2025")):
        _put(pg, x - 30, 88, "Septemb")
        _put(pg, x - 24, 100, "er 30,")
        _put(pg, x, 112, year, right=True)
    for x, year in ((440, "2026"), (500, "2025")):
        _put(pg, x, 100, year, right=True)
    for y, name, vals in ((135, "EBITDA (5)", ("45.76", "44.66", "81.32", "68.25")),
                          (150, "PAT Margin (7)", ("12.15", "14.40", "13.73", "12.74"))):
        _put(pg, 60, y, name)
        for x, v in zip((310, 360, 440, 500), vals, strict=True):
            _put(pg, x, y, v, right=True)


def test_a_month_broken_across_two_lines_names_the_stub_period():
    table = read_table(_page(_broken_months))
    assert [c.period for c in table.columns] == ["Sep-2026", "Sep-2025", "FY26", "FY25"]


def test_category_shares_with_an_undisclosed_share_count_in_the_sentence():
    text = ["The portion of the Offer being not more than 50% of the Offer consisting of not more than [●] "
            "Equity Shares which shall be available for allocation to QIBs (including Anchor Investors)"]
    found = _text_candidates(SPECS["qib_portion_pct"], page(0, text), "DEFINITIONS")
    assert [c.value for c in found] == [Decimal(50)]


def test_three_columns_read_as_one_line_never_give_one_category_anothers_share():
    text = ["Not more than 50% of the Offer Not less than 15% of the Offer or Not less than 35% of the Offer or "
            "shall be Allotted to QIBs. the Offer less allocation to QIB Offer less allocation to QIBs and"]
    found = _text_candidates(SPECS["qib_portion_pct"], page(0, text), "OFFER STRUCTURE")
    assert Decimal(35) not in [c.value for c in found] and Decimal(15) not in [c.value for c in found]


# -- wordings met across eight RHPs of December 2026 ----------------------------------------------


def _found(field: str, text: str) -> list[str]:
    return [m.group("value") for p in SPECS[field].patterns for m in p.finditer(text)]


def test_incorporation_and_office_wordings():
    text = ("Our Company was incorporated as ‘Acme Labs Private Limited’ at Chennai, Tamil Nadu as a private limited "
            "company under the Companies Act, 2013, pursuant to a certificate of incorporation dated April 30, 2015, "
            "issued by the RoC. Registered and Corporate Office: Acme House, 2nd Floor, Ring Road, Surat – 395 006, "
            "Gujarat, India. Contact Person: A Person")
    assert _found("incorporation_date", text) == ["April 30, 2015"]
    assert _found("original_name", text) == ["Acme Labs Private Limited"]
    office = "Acme House, 2nd Floor, Ring Road, Surat – 395 006, Gujarat, India"
    assert _found("registered_office", text) == [office] == _found("corporate_office", text)
    assert _found("registered_office", "Changes in the Registered Office of our Company in India") == []


def test_ratio_and_expense_names():
    for field, name in (("ebitda_reported", "2. EBIDTA (2) ₹ in million"),
                        ("ebitda_margin_reported", "EBIDTA Margin (3) %"),
                        ("roe_reported", "7. ROE (7) % *Not annualised Notes:"),
                        ("depreciation_amortisation", "Depreciation, Amortization and Impairment Expense")):
        assert label_matches(SPECS[field], Row(name, None, [], 0.0)), name


def test_row_letters_and_unit_columns_are_not_part_of_the_name():
    for printed, name in (("Total income (A)", "Total income"), ("Total assets (A)+(B)", "Total assets"),
                          ("Profit before tax (E)=(C)+(D)", "Profit before tax"),
                          ("Total Assets (A+B)", "Total Assets"),
                          ("EBITDA ₹ (in million)", "EBITDA"),
                          ("Deferred tax asset (Net)", "Deferred tax asset (Net)")):
        assert clean_label(printed) == name


def test_net_asset_value_headed_by_its_name_on_the_left_and_a_unit_on_the_right():
    """The figure is set far to the right of a heading that gives only the unit."""
    def build(pg):
        _put(pg, 180, 100, "Net Asset Value per Equity Share")
        _put(pg, 467, 100, "In Rs.")
        for y, day, value in ((115, "As at March 31, 2026", "3.14"), (130, "As at September 30, 2026", "3.17")):
            _put(pg, 93, y, day)
            _put(pg, 551, y, value, right=True)
    found = {(c.field, c.period): c.value for c in read_date_tables(_page(build))[0]}
    assert found == {("nav_per_share", "FY26"): Decimal("3.14"), ("nav_per_share", "Sep-2026"): Decimal("3.17")}


def test_standalone_accounts_with_a_subsidiary_that_is_not_consolidated():
    text = ("The Restated Financial Information for Fiscal 2026 included in this Red Herring Prospectus are derived "
            "from audited special purpose statements and audited standalone statements as of March 31, 2026.")
    sections = SectionMap([], 1, 0)
    found = find_basis_statement([page(0, [text])], sections)
    assert found is not None and found.all_standalone
    assert find_basis_statement([page(0, [text]), page(1, ["Restated Consolidated Financial Information"])],
                                sections) is None


def test_no_subsidiary_and_no_joint_venture_means_standalone_accounts():
    sections = SectionMap([], 1, 0)
    found = find_basis_statement([page(0, ["Our Company does not have any subsidiaries or joint ventures."])], sections)
    assert found is not None and found.all_standalone
    assert find_basis_statement([page(0, ["Our Company does not have any subsidiaries."])], sections) is None


def test_profit_before_the_share_of_associates_is_another_subtotal():
    """Both lines can be printed, one above the share of associates' profit and one below it."""
    spec = SPECS["profit_before_exceptional_items_and_tax"]
    for name, same in (("Profit before exceptional items and tax", True),
                       ("Profit before exceptional items, share of (loss)/profit in joint venture and tax", True),
                       ("Profit before share of profit of an associate, exceptional items and tax", False),
                       ("Profit before share of profit of an associate", False)):
        assert label_matches(spec, Row(name, None, [], 0.0)) is same, name


def test_the_face_value_before_a_sub_division_is_not_the_one_offered():
    text = ("each equity share of our Company of face value of ₹10 each was sub-divided into Equity Shares of face "
            "value of ₹2 each")
    assert _found("face_value", text) == ["2"]
