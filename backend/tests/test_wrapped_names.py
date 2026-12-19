"""Layouts first met in Krishna Buildspace's RHP (held out once on 19 December 2026, then a development
document): roman serials with no full stop, group headings with a bare number, one row's figures printed
on two lines, measures and peer names wrapped above and below their figures. Every company here is made up."""
from __future__ import annotations

from decimal import Decimal

import pymupdf

from capcheck.domain.numbers import Unit
from capcheck.extract.basis_tables import _BROKEN_NAME, _NOTE_MARKS, read_peer_table
from capcheck.extract.candidates import _AUDITORS_REPORT, _text_candidates, clean_label, label_matches
from capcheck.pdf.tables import _EPS_HEADING, Row, read_table
from tests.test_sections import page
from tests.test_workings_layouts import SPECS, _page, _put


def test_roman_serials_with_no_full_stop():
    for printed, name in (("I Revenue from operations", "Revenue from operations"),
                          ("VII Profit after tax", "Profit after tax"), ("IV Total Expenses", "Total Expenses")):
        assert clean_label(printed) == name
    # A word that only starts with those letters, or an abbreviation after it, is left alone.
    assert clean_label("Investments") == "Investments"
    assert clean_label("IV EBITDA") == "IV EBITDA"


def _groups(pg: pymupdf.Page) -> None:
    for x, year in ((400, "2026"), (480, "2025")):
        _put(pg, x, 100, f"March 31, {year}", right=True)
    for y, name, cells in ((130, "2 Non-current liabilities", ()), (145, "Borrowings", ("90.00", "80.00")),
                           (160, "3 Current liabilities", ()), (175, "Borrowings", ("70.00", "65.00"))):
        _put(pg, 60, y, name)
        for x, c in zip((400, 480), cells, strict=False):
            _put(pg, x, y, c, right=True)


def test_a_group_heading_with_a_bare_number_qualifies_the_rows_below_it():
    rows = [r for r in read_table(_page(_groups)).rows if r.cells]
    assert [(r.label, (r.context or "").lower()) for r in rows] == \
        [("Borrowings", "non-current"), ("Borrowings", "current")]


def _split_figures(pg: pymupdf.Page) -> None:
    for x, year in ((340, "2026"), (410, "2025"), (480, "2024")):
        _put(pg, x, 100, f"March 31, {year}", right=True)
    for y, name, cells in ((130, "Finance costs", ("30.00", "20.00", "10.00")),
                           (150, "Depreciation", ("14.00", None, None)), (156, "", (None, "17.00", "25.00")),
                           (176, "Other expenses", ("5.00", "6.00", "7.00"))):
        _put(pg, 60, y, name)
        for x, c in zip((340, 410, 480), cells, strict=True):
            if c:
                _put(pg, x, y, c, right=True)


def test_one_rows_figures_on_two_lines_are_read_as_one_row():
    rows = read_table(_page(_split_figures)).rows
    assert [(r.label, [c.value for c in r.cells]) for r in rows] == [
        ("Finance costs", [Decimal("30.00"), Decimal("20.00"), Decimal("10.00")]),
        ("Depreciation", [Decimal("14.00"), Decimal("17.00"), Decimal("25.00")]),
        ("Other expenses", [Decimal("5.00"), Decimal("6.00"), Decimal("7.00")])]


def _unit_column(pg: pymupdf.Page) -> None:
    _put(pg, 60, 100, "Particulars")
    _put(pg, 160, 100, "Unit")
    for x, year in ((340, "2026"), (420, "2025")):
        _put(pg, x, 100, f"Fiscal {year}", right=True)
    rows = ((125, "EBITDA", "(%)", "Margin", ("15.88", "16.55")), (155, "PAT", "(%)", "Margin", ("9.10", "8.20")))
    for y, top, unit, low, cells in rows:
        _put(pg, 60, y - 6, top)
        _put(pg, 160, y, unit)
        _put(pg, 60, y + 6, low)
        for x, c in zip((340, 420), cells, strict=True):
            _put(pg, x, y, c, right=True)


def test_a_measure_wrapped_around_its_figures_under_a_unit_heading():
    rows = read_table(_page(_unit_column)).rows
    assert [(r.label, [c.value for c in r.cells], r.unit) for r in rows] == [
        ("EBITDA Margin", [Decimal("15.88"), Decimal("16.55")], Unit.PERCENT),
        ("PAT Margin", [Decimal("9.10"), Decimal("8.20")], Unit.PERCENT)]


def _wrapped_peers(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Comparison with Listed Industry Peers:")
    _put(pg, 60, 88, "Name of the company")
    for x, h in ((250, "Face value"), (330, "Revenue"), (400, "EPS"), (460, "P/E"), (510, "RoNW"), (560, "CMP")):
        _put(pg, x, 88, h, right=True)
    rows = ((120, ("Issuer Works Limited",), ("10", "600.00", "5.59", "-", "26.28", "-")),
            (152, ("Alpha Contracts", "India Ltd**"), ("2", "1,000.00", "4.64", "23.06", "4.57", "107.00")),
            (186, ("B. K. Beta &", "Sons Ltd.**"), ("1", "4,000.00", "3.77", "22.31", "6.07", "84.09")),
            (222, ("Gamma Civil", "Projects Limited**"), ("10", "300.00", "2.50", "15.00", "7.10", "37.50")))
    _put(pg, 60, 131, "Industry Peers:")
    for y, name, cells in rows:
        for k, line in enumerate(reversed(name)):
            _put(pg, 60, y - 10 * k, line)
        for x, c in zip((250, 330, 400, 460, 510, 560), cells, strict=True):
            _put(pg, x, y, c, right=True)


def test_a_peer_name_that_starts_above_its_figures_is_not_given_to_the_peer_before():
    table = read_peer_table(_page(_wrapped_peers))
    assert table is not None
    peers = [r for r in table.rows if not r.is_issuer]
    assert [r.name for r in peers] == ["Alpha Contracts India Ltd", "B. K. Beta & Sons Ltd.",
                                       "Gamma Civil Projects Limited"]
    assert [r.cells["pe"][1] for r in peers] == [Decimal("23.06"), Decimal("22.31"), Decimal("15.00")]


def test_parts_of_two_names_are_never_a_verified_name():
    for broken in ("India Ltd** B. K. Beta &", "Sons Ltd.**", "& Company Limited", "Limited", "Alpha Limited Gamma"):
        assert _BROKEN_NAME.search(broken), broken
    for whole in ("Alpha Contracts India Ltd", "B. K. Beta & Sons Ltd.", "Gamma Projects Limited (formerly Delta)",
                  "Sonsie Foods Limited", "Andhra Pipes Limited"):
        assert not _BROKEN_NAME.search(whole), whole
    assert _NOTE_MARKS.sub("", "Alpha Contracts India Ltd**") == "Alpha Contracts India Ltd"


def test_registrar_after_a_slash_and_under_a_heading():
    for text in ("Registrar to the Offer/ Alpha Registry India Private Limited (formerly Beta)",
                 "Registrar to the Offer Name: Alpha Registry India Private Limited Address: 247 Park"):
        found = _text_candidates(SPECS["registrar"], page(1, [text]), "GENERAL INFORMATION")
        assert [c.printed for c in found] == ["Alpha Registry India Private Limited"], text


def test_plural_and_short_kpi_names():
    assert label_matches(SPECS["pat_margin_reported"], Row("PAT margins (6)", None, [], 0.0))
    assert label_matches(SPECS["order_book"], Row("Order Book (12)", None, [], 0.0))
    assert not label_matches(SPECS["order_book"], Row("Order Book to Sales", None, [], 0.0))


def test_the_auditors_table_and_the_eps_heading():
    assert _AUDITORS_REPORT.search("We did not audit the financial statements of two subsidiaries")
    assert _EPS_HEADING.match("Basic & diluted earnings per equity share")
