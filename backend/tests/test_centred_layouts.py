"""Layouts first met in a consolidated RHP (Molbio, held out once on 18 December 2026, then a
development document): the consolidated basis stated by defining the restated information as the
Group's, numbered statement rows ("IX.") with arabic workings ("(1+2)"), a KPI table whose rows
are centred vertically with a Unit column, a peer table whose names wrap round their figures,
"Price / earnings ratio" as the P/E heading, "BID / OFFER" with spaces round the slash, a lone NAV
figure right of its heading, and a numbered, wrapped EPS heading."""
from __future__ import annotations

from decimal import Decimal

import pymupdf

from capcheck.extract.basis import find_basis_statement
from capcheck.extract.basis_tables import read_date_tables, read_peer_table
from capcheck.extract.candidates import _text_candidates, clean_label, label_matches, load_specs
from capcheck.extract.verify import CHECKS
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import Section, SectionMap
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


def test_consolidated_basis_stated_as_the_restated_information_of_the_company_and_its_subsidiaries():
    pages = [page(0, ["Financial data Unless stated otherwise, the financial information in this Red Herring "
                      "Prospectus is derived from the Restated Financial Information. The restated financial "
                      "information of our Company and its Subsidiaries (the Group) as at and for the financial "
                      "years ended March 31, 2026, March 31, 2025 and March 31, 2024."])]
    statement = find_basis_statement(pages, SectionMap([], 1, 0))
    assert statement is not None
    assert statement.standalone_periods == frozenset() and not statement.all_standalone
    assert "Company and its Subsidiaries" in statement.quote


def test_numbered_rows_with_arabic_workings_keep_their_names():
    assert clean_label("IX. Restated profit / (loss) for the year (VII-VIII)") == \
        "Restated profit / (loss) for the year"
    assert clean_label("Total assets (1+2)") == "Total assets"
    assert clean_label("Total equity and liabilities (1+2+3)") == "Total equity and liabilities"
    assert SPECS["pat"].label.match("Restated profit / (loss) for the year")
    assert SPECS["total_assets"].label.match("Total assets")


def test_kpi_names_with_their_abbreviation_and_a_profit_margin_row():
    assert SPECS["roe_reported"].label.match("Return on Equity (ROE)")
    assert SPECS["roce_reported"].label.match("Return on Capital Employed (ROCE)")
    assert SPECS["pat_margin_reported"].label.match("Profit / (Loss) for the year Margin")
    assert not SPECS["pat"].label.match("Profit / (Loss) for the year Margin")


def _centred_kpis(pg: pymupdf.Page) -> None:
    _put(pg, 60, 80, "Sr. No.")
    _put(pg, 90, 80, "KPI")
    _put(pg, 240, 80, "Unit")
    for x, h in ((350, "March 31, 2026"), (420, "March 31, 2025"), (490, "March 31, 2024")):
        _put(pg, x, 80, h, right=True)
    # Row 1 on one line; row 2 centred: name above and below the line with the number and figures.
    _put(pg, 60, 100, "1")
    _put(pg, 90, 100, "EBITDA")
    _put(pg, 240, 100, "(in million)")
    for x, v in ((350, "3,282.43"), (420, "2,566.39"), (490, "1,850.93")):
        _put(pg, x, 100, v, right=True)
    _put(pg, 90, 114, "Return on Capital Employed")
    _put(pg, 60, 120, "2")
    _put(pg, 240, 120, "(in %)")
    for x, v in ((350, "17.55%"), (420, "20.98%"), (490, "15.80%")):
        _put(pg, x, 120, v, right=True)
    _put(pg, 90, 126, "(ROCE) (%)")
    _put(pg, 90, 140, "Return on Equity")
    _put(pg, 60, 146, "3")
    _put(pg, 240, 146, "(in %)")
    for x, v in ((350, "15.59%"), (420, "16.20%"), (490, "13.20%")):
        _put(pg, x, 146, v, right=True)
    _put(pg, 90, 152, "(ROE) (%)")
    _put(pg, 60, 172, "4")
    _put(pg, 90, 172, "Devices sold")
    _put(pg, 240, 172, "(number)")
    for x, v in ((350, "2,524"), (420, "2,180"), (490, "2,011")):
        _put(pg, x, 172, v, right=True)
    _put(pg, 60, 200, "As certified by the statutory auditors by way of their certificate.")


def test_a_centred_numbered_kpi_table_gives_each_row_its_own_name():
    (pg,) = _pages(_centred_kpis)
    table = read_table(pg)
    assert table is not None and [c.period for c in table.columns] == ["FY26", "FY25", "FY24"]
    rows = {clean_label(r.label): [c.text for c in r.cells] for r in table.rows}
    assert rows["Return on Capital Employed (ROCE)"] == ["17.55%", "20.98%", "15.80%"]
    assert rows["Return on Equity (ROE)"] == ["15.59%", "16.20%", "13.20%"]
    assert rows["EBITDA"] == ["3,282.43", "2,566.39", "1,850.93"]
    assert rows["Devices sold"] == ["2,524", "2,180", "2,011"]  # the note below is not part of the name


def _centred_peers(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "Comparison with listed industry peers")
    heads = ((60, "Name of the Company"), (240, "Revenue"), (290, "Face"), (330, "EPS"), (380, "EPS"),
             (440, "Price"), (490, "Return"), (540, "NAV"))
    for x, h in heads:
        _put(pg, x, 80, h)
    for x, h in ((240, "(million)"), (290, "value"), (330, "(Basic)"), (380, "(Diluted)"), (440, "/earnings"),
                 (490, "on Net"), (540, "Per")):
        _put(pg, x, 90, h)
    for x, h in ((440, "ratio"), (490, "Worth (%)"), (540, "Share")):
        _put(pg, x, 100, h)
    cols = (280, 310, 360, 410, 470, 520, 575)
    # The issuer: name above and below its figures.
    _put(pg, 60, 117, "Issuer Diagnostics")
    for x, v in zip(cols, ("14,456.87", "1", "14.77", "14.77", "[●]", "14.55%", "101.51"), strict=True):
        _put(pg, x, 122, v, right=True)
    _put(pg, 60, 127, "Limited*")
    _put(pg, 60, 140, "Listed Peers")
    _put(pg, 60, 155, "Alpha Medical Limited")
    for x, v in zip(cols, ("18,752.59", "5", "31.79", "31.75", "52.61", "10.37%", "306.45"), strict=True):
        _put(pg, x, 155, v, right=True)
    _put(pg, 60, 170, "Beta Healthcare")
    for x, v in zip(cols, ("16,458.46", "2", "9.19", "9.19", "63.72", "12.56%", "72.98"), strict=True):
        _put(pg, x, 175, v, right=True)
    _put(pg, 60, 180, "Limited")
    _put(pg, 60, 200, "Source: annual reports of the peers.")


def test_a_peer_table_whose_names_wrap_round_their_figures():
    (pg,) = _pages(_centred_peers)
    table = read_peer_table(pg)
    assert table is not None
    assert table.headings["pe"].lower().startswith("price")  # "Price / earnings ratio" is the multiple
    issuer = [r for r in table.rows if r.is_issuer]
    peers = [r for r in table.rows if not r.is_issuer]
    assert [r.name for r in issuer] == ["Issuer Diagnostics Limited*"]
    assert [r.name for r in peers] == ["Alpha Medical Limited", "Beta Healthcare Limited"]
    assert peers[1].cells["pe"][1] == Decimal("63.72")
    assert peers[1].cells["nav"][1] == Decimal("72.98")
    assert "price" not in peers[0].cells


def test_cover_dates_with_spaces_round_the_slash():
    pg = page(1, ["BID / OFFER PERIOD ANCHOR INVESTOR BID / OFFER OPENS AND CLOSES ON Friday, August 7, 2026 "
                  "BID / OFFER OPENS ON Monday, August 10, 2026 BID / OFFER CLOSES ON# Wednesday, August 12, 2026"])
    got = {f: [str(c.value) for c in _text_candidates(SPECS[f], pg, "COVER PAGE") if not c.placeholder]
           for f in ("anchor_bidding_date", "offer_open_date", "offer_close_date")}
    assert got == {"anchor_bidding_date": ["2026-08-07"], "offer_open_date": ["2026-08-10"],
                   "offer_close_date": ["2026-08-12"]}


def test_face_value_before_a_subdivision_is_not_the_offered_face_value():
    pg = page(1, ["subdivision of equity shares of face value of ₹ 10 each into Equity Shares of face value of "
                  "₹ 1 each, pursuant to the resolution"])
    assert [c.value for c in _text_candidates(SPECS["face_value"], pg, "COVER PAGE")] == [Decimal("1")]


def test_a_lead_managers_note_on_other_issues_is_not_the_designated_exchange():
    pg = page(469, ["benchmark index considered is NIFTY 50 where NSE is the designated stock exchange and "
                    "SENSEX where BSE is the designated stock exchange, as disclosed by the respective Issuer"])
    assert _text_candidates(SPECS["designated_stock_exchange"], pg, "OTHER REGULATORY AND STATUTORY DISCLOSURES") == []


def _nav_table(pg: pymupdf.Page) -> None:
    _put(pg, 60, 60, "IV. Net Asset Value (NAV) per Equity Share")
    _put(pg, 170, 80, "As at")
    _put(pg, 350, 80, "NAV per Equity Share (in Rs.)")
    _put(pg, 60, 92, "March 31, 2026")
    _put(pg, 515, 92, "101.51", right=True)


def test_a_lone_nav_figure_right_of_its_heading_is_read():
    (pg,) = _pages(_nav_table)
    cands, _ = read_date_tables(pg)
    assert [(c.field, c.period, c.value) for c in cands] == [("nav_per_share", "FY26", Decimal("101.51"))]


def _numbered_eps(pg: pymupdf.Page) -> None:
    for x, h in ((350, "March 31, 2026"), (420, "March 31, 2025")):
        _put(pg, x, 60, h, right=True)
    _put(pg, 60, 75, "Restated profit for the year")
    for x, v in ((350, "1,641.40"), (420, "1,385.79")):
        _put(pg, x, 75, v, right=True)
    _put(pg, 60, 90, "XV. Restated earnings per equity")
    _put(pg, 60, 100, "share (EPS) (face value - Rs. 1 each)")
    _put(pg, 60, 110, "Basic, computed on the basis of")
    for x, v in ((350, "14.77"), (420, "12.87")):
        _put(pg, x, 110, v, right=True)
    _put(pg, 60, 125, "Diluted, computed on the basis of")
    for x, v in ((350, "14.77"), (420, "12.86")):
        _put(pg, x, 125, v, right=True)


def test_basic_and_diluted_rows_under_a_numbered_wrapped_eps_heading():
    (pg,) = _pages(_numbered_eps)
    table = read_table(pg)
    rows = {r.label: r for r in table.rows}
    basic = next(r for label, r in rows.items() if label.startswith("Basic"))
    diluted = next(r for label, r in rows.items() if label.startswith("Diluted"))
    assert basic.context == "eps" and diluted.context == "eps"
    assert label_matches(SPECS["eps_basic"], basic) and not label_matches(SPECS["eps_diluted"], basic)
    assert label_matches(SPECS["eps_diluted"], diluted)


def test_restated_statements_chapter_with_no_basis_in_its_title():
    sections = SectionMap([Section("SUMMARY FINANCIAL INFORMATION", "SUMMARY FINANCIAL INFORMATION", 2, 78, 78, 83,
                                   True),
                           Section("RESTATED FINANCIAL INFORMATION", "RESTATED FINANCIAL INFORMATION", 2, 290, 290,
                                   387, True)], 1, 0)
    found = sections.find("RESTATED CONSOLIDATED FINANCIAL STATEMENTS")
    assert found is not None and found.key == "RESTATED FINANCIAL INFORMATION"


def test_ebitda_margin_may_be_stated_on_total_income():
    check = next(c for c in CHECKS if c.target == "ebitda_margin_reported")
    v = {"ebitda_reported": Decimal("3282.43"), "revenue_from_operations": Decimal("14456.87"),
         "total_income": Decimal("14551.70")}
    assert round(check.compute(v), 2) != Decimal("22.56")
    name, fields, compute = check.alternatives[0]
    assert "total income" in name and round(compute(v), 2) == Decimal("22.56")
