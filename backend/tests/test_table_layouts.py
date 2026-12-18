"""Table layouts met on RHPs other than Tonbo: a numbered KPI table with unit and GAAP columns
and names that wrap below their figures; a peer table whose "EPS" heading sits over "Basic" and
"Diluted" sub-headings and that runs on to a second page; Basis tables dated "Fiscal 2026" with
one "Basic and Diluted" column. Every figure is invented."""

from decimal import Decimal

import pymupdf

from capcheck.extract.basis_tables import read_date_tables, read_peer_table
from capcheck.extract.candidates import clean_label
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.tables import read_table

FONT = 8


def _put(page: pymupdf.Page, x: float, y: float, text: str, right: bool = False) -> None:
    if right:
        x -= pymupdf.get_text_length(text, fontsize=FONT)
    page.insert_text((x, y), text, fontsize=FONT)


def _pages(*builders) -> list:
    doc = pymupdf.open()
    for build in builders:
        build(doc.new_page(width=842, height=595))
    with PyMuPDFBackend(doc.tobytes()) as b:
        return [b.read_page(i) for i in range(len(builders))]


def _kpi(page: pymupdf.Page) -> None:
    _put(page, 60, 50, "Key Performance Indicators (in Rs. million, unless otherwise indicated)")
    cols = (560, 660, 760)
    for x, h in zip(cols, ("March 31, 2026", "March 31, 2025", "March 31, 2024"), strict=False):
        _put(page, x, 80, h, right=True)
    rows = [  # serial, name first line, unit, GAAP, figures, name continuation lines
        ("11", "EBITDA(11)", "Rs. million", "NON-GAAP", ("600", "500", "400"), []),
        ("12", "EBITDA", "%", "NON-GAAP", ("20.00%", "NA", "NA"), ["growth rate(12)"]),
        ("13", "EBITDA", "%", "NON-GAAP", ("30.00%", "25.00%", "20.00%"), ["margin(13)"]),
        ("18", "Return on", "%", "NON-GAAP", ("15.00%", "14.00%", "13.00%"), ["equity(18)"]),
        ("19", "Return on", "%", "NON-GAAP", ("16.00%", "15.00%", "14.00%"), ["capital", "employed(19", ")"]),
    ]
    y = 100
    for serial, name, unit, gaap, figures, more in rows:
        _put(page, 60, y, serial)
        _put(page, 80, y, name)
        _put(page, 180, y, unit)
        _put(page, 240, y, gaap)
        for x, f in zip(cols, figures, strict=False):
            _put(page, x, y, f, right=True)
        for extra in more:
            y += 11
            _put(page, 80, y, extra)
        y += 14


def test_numbered_kpi_rows_keep_their_wrapped_names_and_drop_the_unit_and_gaap_columns():
    (page,) = _pages(_kpi)
    table = read_table(page)
    assert table is not None
    labels = {clean_label(r.label): [c.text for c in r.cells] for r in table.rows}
    assert labels["EBITDA"] == ["600", "500", "400"]
    assert labels["EBITDA margin"] == ["30.00%", "25.00%", "20.00%"]
    assert labels["Return on equity"] == ["15.00%", "14.00%", "13.00%"]
    assert labels["Return on capital employed"] == ["16.00%", "15.00%", "14.00%"]
    # the growth row's name does not run into the EBITDA row above it
    assert not any("growth" in k and v == ["600", "500", "400"] for k, v in labels.items())


_PEER_X = {"name": 60, "basis": 150, "rev": 300, "face": 350, "price": 420, "pe": 480, "basic": 540,
           "diluted": 600, "ronw": 660, "nav": 740}


def _peer_heading(page: pymupdf.Page) -> None:
    _put(page, _PEER_X["name"], 60, "Name of the")
    _put(page, _PEER_X["basis"], 60, "Standalone /")
    _put(page, 250, 60, "Total revenue")
    _put(page, 330, 60, "Face")
    _put(page, 400, 60, "Closing price")
    _put(page, 470, 60, "P/E ratio")
    _put(page, 560, 60, "EPS")
    _put(page, 650, 60, "RoNW")
    _put(page, 720, 60, "Net asset")
    _put(page, _PEER_X["name"], 71, "company")
    _put(page, _PEER_X["basis"], 71, "consolidated")
    _put(page, 250, 71, "(₹ in million)")
    _put(page, 330, 71, "value")
    _put(page, 470, 71, "(x)")
    _put(page, 650, 71, "(%)")
    _put(page, 720, 71, "value per share")
    _put(page, 520, 82, "Basic")
    _put(page, 585, 82, "Diluted")


def _peer_row(page: pymupdf.Page, y: float, name: str, cells: tuple[str, ...]) -> None:
    _put(page, _PEER_X["name"], y, name)
    _put(page, _PEER_X["basis"], y, "Consolidated")
    for key, text in zip(("rev", "face", "price", "pe", "basic", "diluted", "ronw", "nav"), cells, strict=False):
        _put(page, _PEER_X[key], y, text, right=True)


def _peers_1(page: pymupdf.Page) -> None:
    _peer_heading(page)
    _peer_row(page, 100, "Our Company", ("1,000", "1", "[●]", "[●]", "10.00", "9.90", "20.00%", "50.00"))
    _peer_row(page, 115, "Alpha Limited", ("2,000", "1", "300.00", "30.00", "10.10", "10.00", "12.00%", "80.00"))


def _peers_2(page: pymupdf.Page) -> None:
    _peer_heading(page)
    _peer_row(page, 100, "Beta Limited", ("3,000", "2", "400.00", "20.00", "20.10", "20.00", "15.00%", "90.00"))


def test_eps_basic_and_diluted_under_one_heading_are_read_as_two_columns():
    first, second = _pages(_peers_1, _peers_2)
    table = read_peer_table(first)
    assert table is not None
    issuer, alpha = table.rows
    assert issuer.is_issuer and not alpha.is_issuer
    assert alpha.cells["eps_basic"][1] == Decimal("10.10")
    assert alpha.cells["eps_diluted"][1] == Decimal("10.00")
    assert alpha.cells["pe"][1] == Decimal("30.00")
    # the second page repeats the heading; its first row is a peer, not the issuer
    cont = read_peer_table(second, first_page=False)
    assert cont is not None and [r.is_issuer for r in cont.rows] == [False]
    assert cont.rows[0].cells["eps_diluted"][1] == Decimal("20.00")


def _fiscal_eps(page: pymupdf.Page) -> None:
    _put(page, 60, 60, "1. Basic and diluted earnings per Equity Share (EPS)")
    _put(page, 60, 80, "Financial Year")
    _put(page, 300, 80, "Basic and Diluted EPS (in ₹)")
    _put(page, 460, 80, "Weight")
    for y, (label, eps, weight) in zip((95, 107, 119), (("Fiscal 2026", "6.00", "3"), ("Fiscal 2025", "3.00", "2"),
                                                       ("Fiscal 2024", "1.50", "1")), strict=False):
        _put(page, 60, y, label)
        _put(page, 380, y, eps, right=True)
        _put(page, 475, y, weight, right=True)
    _put(page, 60, 131, "Weighted Average")
    _put(page, 380, 131, "4.25", right=True)


def test_fiscal_year_rows_and_a_combined_basic_and_diluted_column():
    (page,) = _pages(_fiscal_eps)
    cands, weights = read_date_tables(page)
    got = {(c.field, c.period): c.value for c in cands}
    for fld in ("eps_basic", "eps_diluted"):
        assert got[(fld, "FY26")] == Decimal("6.00")
        assert got[(fld, "FY24")] == Decimal("1.50")
    assert any(v == Decimal("4.25") for (f, p), v in got.items() if f.startswith("weighted_average_eps"))
    assert weights
