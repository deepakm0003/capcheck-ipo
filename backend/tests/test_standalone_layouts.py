"""Layouts first met in a standalone RHP with no subsidiaries (development document since
18 December 2026): roman-numeral row workings, a peer table above the KPI table on one page,
peer comparisons with one company per column, bare-year rows under "Fiscal", a peer table with
headings centred over several lines, and a boxed cover."""
from __future__ import annotations

from decimal import Decimal

import pymupdf

from capcheck.extract.basis import find_basis_statement
from capcheck.extract.basis_tables import read_date_tables, read_peer_table
from capcheck.extract.candidates import _text_candidates, clean_label, load_specs
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap
from capcheck.pdf.tables import read_table
from tests.test_sections import page

FONT = 8
SPECS = {s.id: s for s in load_specs("rhp")[1]}


def _put(pg: pymupdf.Page, x: float, y: float, text: str, right: bool = False) -> None:
    if right:
        x -= pymupdf.get_text_length(text, fontsize=FONT)
    pg.insert_text((x, y), text, fontsize=FONT)


def _pages(*builders) -> list:
    doc = pymupdf.open()
    for build in builders:
        build(doc.new_page(width=595, height=842))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return [b.read_page(i) for i in range(len(builders))]


def test_roman_numeral_workings_and_glued_footnotes_are_not_part_of_the_name():
    assert clean_label("Total Revenue (I + II)") == "Total Revenue"
    assert clean_label("Profit before exceptional items and tax (III - IV)") == \
        "Profit before exceptional items and tax"
    assert clean_label("Profit for the year (period) (IX + XII)") == "Profit for the year (period)"
    assert clean_label("EBITDA1") == "EBITDA"
    assert clean_label("Return on Equity11") == "Return on Equity"
    assert clean_label("(ii) Other income") == "Other income"  # list markers still go
    assert SPECS["total_income"].label.match("Total Revenue")
    assert not SPECS["total_income"].label.match("Total Revenue from operations")
    assert SPECS["profit_before_exceptional_items_and_tax"].label.match("Profit before exceptional items and tax")
    assert SPECS["pat"].label.match("Profit for the year (period)")


def _peer_then_kpi(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Comparison with Listed Industry Peers")
    for x, h in ((250, "Face Value"), (330, "Sales"), (400, "EPS"), (460, "P/E"), (520, "CMP")):
        _put(pg, x, 80, h, right=True)
    _put(pg, 60, 80, "Companies")
    for y, name, cells in ((95, "Alpha Limited", ("10", "500.00", "2.00", "-", "-")),
                           (107, "Beta Limited", ("10", "900.00", "3.00", "30.00", "90.00"))):
        _put(pg, 60, y, name)
        for x, c in zip((250, 330, 400, 460, 520), cells, strict=True):
            _put(pg, x, y, c, right=True)
    _put(pg, 60, 140, "Key Performance Indicators. The KPIs below were approved by the Audit Committee of our Company.")
    _put(pg, 300, 165, "Period ended", right=True)
    _put(pg, 300, 175, "June 30, 2026", right=True)
    for x, h in ((380, "Fiscal 2026"), (460, "Fiscal 2025"), (540, "Fiscal 2024")):
        _put(pg, x, 175, h, right=True)
    for y, name, cells in ((190, "EBITDA1", ("100.00", "400.00", "300.00", "200.00")),
                           (202, "Return on Equity2", ("5.00%", "20.00%", "18.00%", "15.00%"))):
        _put(pg, 60, y, name)
        for x, c in zip((300, 380, 460, 540), cells, strict=True):
            _put(pg, x, y, c, right=True)


def test_a_kpi_table_below_a_peer_table_keeps_its_own_periods():
    (pg,) = _pages(_peer_then_kpi)
    table = read_table(pg)
    assert [c.period for c in table.columns] == ["Jun-2026", "FY26", "FY25", "FY24"]
    rows = {clean_label(r.label): [c.text for c in r.cells] for r in table.rows}
    assert rows["EBITDA"] == ["100.00", "400.00", "300.00", "200.00"]
    assert "Beta Limited" not in rows  # the peer table above is not part of it


def _company_columns(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Comparison with Peers: three months period ended June 30, 2026")
    for x, h in ((300, "Alpha"), (380, "Beta Steel"), (460, "Gamma Pipes")):
        _put(pg, x, 80, h, right=True)
        _put(pg, x, 90, "Limited", right=True)
    for y, name, cells in ((105, "Revenue from Operations", ("100.00", "700.00", "900.00")),
                           (117, "EBITDA", ("10.00", "70.00", "90.00"))):
        _put(pg, 60, y, name)
        for x, c in zip((300, 380, 460), cells, strict=True):
            _put(pg, x, y, c, right=True)


def test_columns_headed_by_companies_never_take_a_period():
    (pg,) = _pages(_company_columns)
    table = read_table(pg)
    assert table.company_columns
    assert all(c.period is None for c in table.columns)


def _bare_years(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Return on Net Worth (RoNW)")
    _put(pg, 60, 80, "Fiscal")
    _put(pg, 300, 80, "RoNW (%)", right=True)
    _put(pg, 400, 80, "Weight", right=True)
    for y, (yr, v, w) in zip((95, 107, 119), (("2024", "27.98", "1"), ("2025", "38.85", "2"), ("2026", "26.28", "3")),
                             strict=True):
        _put(pg, 60, y, yr)
        _put(pg, 300, y, v, right=True)
        _put(pg, 400, y, w, right=True)
    _put(pg, 60, 131, "Weighted Average")
    _put(pg, 300, 131, "30.75", right=True)
    _put(pg, 60, 147, "Period ended June 30, 2026^")
    _put(pg, 300, 147, "8.20", right=True)
    _put(pg, 60, 165, "^Not Annualized")


def test_bare_year_rows_under_a_fiscal_heading_and_a_period_ended_row():
    (pg,) = _pages(_bare_years)
    cands, weights = read_date_tables(pg)
    got = {(c.field, c.period): c.value for c in cands}
    assert got[("ronw_reported", "FY24")] == Decimal("27.98")
    assert got[("ronw_reported", "FY26")] == Decimal("26.28")
    assert got[("ronw_reported", "Jun-2026")] == Decimal("8.20")
    assert got[("weighted_average_ronw", None)] == Decimal("30.75")
    assert weights[("ronw_reported", "FY25")] == Decimal("2")


def test_a_year_in_running_text_is_not_a_row_without_a_fiscal_heading():
    def text_only(pg: pymupdf.Page) -> None:
        _put(pg, 60, 80, "RoNW (%)")
        _put(pg, 60, 95, "2024 was a year of growth 27.98 1")
    (pg,) = _pages(text_only)
    cands, _ = read_date_tables(pg)
    assert not cands


def _centred_peer_heading(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Comparison with Listed Industry Peers:")
    _put(pg, 250, 80, "Face", right=True)
    for x, h in ((330, "Sales"), (400, "EPS"), (460, "P/E"), (500, "RoNW"), (550, "CMP")):
        _put(pg, x, 88, h, right=True)
    _put(pg, 140, 96, "Companies")
    _put(pg, 250, 96, "Value", right=True)
    _put(pg, 330, 104, "(₹ in Lakhs)", right=True)
    rows = ((120, "Issuer Supreme Limited", ("10", "600.00", "5.59", "-", "26.28%", "-")),
            (134, "Alpha Steel Tubes Limited", ("10", "1,000.00", "4.64", "23.06", "4.57%", "107.00")),
            (146, "Beta Pipes Limited", ("1", "4,000.00", "3.77", "22.31", "6.07%", "84.09")))
    _put(pg, 130, 127, "Peer Groups:*")
    for y, name, cells in rows:
        _put(pg, 60, y if y != 120 else 115, name)
        for x, c in zip((250, 330, 400, 460, 500, 550), cells, strict=True):
            _put(pg, x, y if y != 120 else 115, c, right=True)


def test_peer_table_with_centred_headings_and_a_sales_column():
    (pg,) = _pages(_centred_peer_heading)
    table = read_peer_table(pg)
    assert table is not None
    peers = [r for r in table.rows if not r.is_issuer]
    assert [r.name for r in peers] == ["Alpha Steel Tubes Limited", "Beta Pipes Limited"]
    assert peers[0].cells["pe"][1] == Decimal("23.06")
    assert peers[0].cells["price"][1] == Decimal("107.00")
    assert peers[1].cells["revenue"][1] == Decimal("4000.00")


def test_a_company_with_no_subsidiaries_is_read_as_standalone_and_cited():
    pages = [page(0, ["CONTENTS"]),
             page(1, ["Restated Financial Information of our Company for Fiscal 2026 and Fiscal 2025."]),
             page(2, ["Subsidiary of our Company. As on the date of this Red Herring Prospectus, our Company does "
                      "not have any subsidiary company."]),
             page(3, ["The Company's standalone financial statements are presented in Indian Rupees."])]
    statement = find_basis_statement(pages, SectionMap([], 1, 0))
    assert statement is not None and statement.all_standalone
    assert statement.page == 3 and "does not have any subsidiary" in statement.quote


def test_no_subsidiary_sentence_is_not_enough_when_consolidated_statements_are_mentioned():
    pages = [page(0, ["Our Company does not have any subsidiary company."]),
             page(1, ["The Company's standalone financial statements are presented in Indian Rupees."]),
             page(2, ["The Restated Consolidated Financial Information of the Group for Fiscal 2024."])]
    assert find_basis_statement(pages, SectionMap([], 1, 0)) is None


def test_no_subsidiary_sentence_alone_is_not_a_basis():
    pages = [page(0, ["Our Company does not have any subsidiary company."])]
    assert find_basis_statement(pages, SectionMap([], 1, 0)) is None


def test_category_shares_stated_as_the_offer_less_the_other_categories():
    text = ("Not more than 50% of the Offer being available for allocation to QIB Bidders. Not less than 15% of the "
            "Offer or the Offer less allocation to QIBs and Retail Individual Bidders will be available for "
            "allocation to Non Institutional Investors. Not less than 35% of the Offer or Offer less allocation to "
            "QIBs and Non- Institutional Bidders will be available for allocation.")
    pg = page(5, [text])
    got = {f: [c.value for c in _text_candidates(SPECS[f], pg, "OFFER STRUCTURE")]
           for f in ("qib_portion_pct", "nii_portion_pct", "retail_portion_pct")}
    assert got == {"qib_portion_pct": [Decimal("50")], "nii_portion_pct": [Decimal("15")],
                   "retail_portion_pct": [Decimal("35")]}


def test_industry_composite_is_the_peer_average_pe():
    pg = page(5, ["Industry Peer Group P/E ratio Particulars P/E Ratio Highest 65.55 Lowest 22.31 "
                  "Industry Composite 36.97 1) The industry high and low"])
    assert [c.value for c in _text_candidates(SPECS["peer_average_pe"], pg, "BASIS FOR OFFER PRICE")] == \
        [Decimal("36.97")]


def _boxed_cover(pg: pymupdf.Page) -> None:
    # Three boxes side by side, each a label over its date, at staggered heights.
    for x, dy, label, day in ((60, 0, "ANCHOR INVESTOR BIDDING DATE", "Tuesday, September 15, 2026"),
                              (230, 6, "BID/ OFFER OPENS ON*", "Wednesday, September 16, 2026"),
                              (400, 12, "BID/ OFFER CLOSES ON**", "Friday, September 18, 2026#")):
        pg.insert_textbox(pymupdf.Rect(x, 100 + dy, x + 150, 140 + dy), f"{label}\n{day}", fontsize=FONT)


def test_boxed_cover_dates_are_read_in_the_text_layers_order():
    pages = _pages(_boxed_cover)
    got = {f: [c.value for c in _text_candidates(SPECS[f], pages[0], "COVER PAGE") if not c.placeholder]
           for f in ("anchor_bidding_date", "offer_open_date", "offer_close_date")}
    assert [str(v[0]) for v in got.values()] == ["2026-09-15", "2026-09-16", "2026-09-18"]


def test_designated_exchange_named_in_full():
    pg = page(1, ["For the purposes of the Offer, the Designated Stock Exchange shall be National Stock Exchange "
                  "of India Limited."])
    assert [c.value for c in _text_candidates(SPECS["designated_stock_exchange"], pg, "COVER PAGE")] == \
        ["National Stock Exchange of India Limited"]
