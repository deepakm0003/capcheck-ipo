import os
import re
from decimal import Decimal

import pytest

from capcheck.domain.numbers import Unit
from capcheck.pdf.model import Page, Word
from capcheck.pdf.tables import PLACEHOLDER, read_table

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")


def layout(rows: list[tuple[float, list[tuple[str, float]]]]) -> Page:
    """rows: (y, [(text, right_edge_x), ...]); each word is 30 pt wide, 10 pt tall."""
    words = []
    for n, (y, items) in enumerate(rows):
        for text, right in items:
            words.append(Word(text, (right - 6 * len(text), y, right, y + 10), n))
    return Page(index=0, width=595, height=842, words=words)


HEADER = [
    (60, [("(in", 470), ("₹", 480), ("million)", 520)]),
    (80, [("For", 340), ("the", 360), ("period", 390), ("For", 430), ("the", 450), ("year", 470), ("ended", 500),
          ("March", 535), ("31,", 550)]),
    (92, [("ended", 350), ("June", 375), ("30,", 392)]),
    (104, [("2026", 392), ("2026", 450), ("2025", 500), ("2024", 550)]),
]


def test_periods_units_and_values():
    page = layout([*HEADER,
                   (130, [("Revenue", 80), ("from", 105), ("Operations", 160), ("360.08", 392), ("3,626.48", 450),
                          ("4,690.80", 500), ("4,281.89", 550)]),
                   (145, [("Restated", 80), ("Profit", 115), ("(177.37)", 392), ("508.80", 450), ("727.57", 500),
                          ("685.43", 550)]),
                   (160, [("Exceptional", 90), ("items", 120), ("-", 392), ("-", 450), ("7.76", 500), ("4.05", 550)]),
                   (800, [("89", 300)])])
    table = read_table(page)
    assert table.unit is Unit.MILLION
    assert [c.period for c in table.columns] == ["Jun-2026", "FY26", "FY25", "FY24"]
    assert table.columns[0].is_stub
    revenue = table.find_rows(re.compile("Revenue from Operations"))[0]
    assert [c.value for c in revenue.cells] == [Decimal("360.08"), Decimal("3626.48"), Decimal("4690.80"),
                                                Decimal("4281.89")]
    pat = table.find_rows(re.compile("Restated Profit"))[0]
    assert pat.cells[0].value == Decimal("-177.37")
    assert table.find_rows(re.compile("Exceptional"))[0].cells[0].value is None  # dash means nil
    assert not table.find_rows(re.compile("^$"))  # page number is not a row


def test_placeholder_and_footnote_reference():
    page = layout([*HEADER,
                   (130, [("Offer", 80), ("Price", 110), ("[●]", 392), ("[●]", 450), ("1.0", 500), ("2.0", 550)]),
                   (145, [("Working", 80), ("Capital", 110), ("Days", 140), ("Refer", 340), ("note", 370), ("1#", 392),
                          ("517", 450), ("280", 500), ("152", 550)]),
                   (160, [("Other", 80), ("1.1", 392), ("2.2", 450), ("3.3", 500), ("4.4", 550)])])
    table = read_table(page)
    price = table.find_rows(re.compile("Offer Price"))[0]
    assert price.cells[0].value == PLACEHOLDER
    wc = table.find_rows(re.compile("Working Capital"))[0]
    assert [table.columns[c.column].period for c in wc.cells] == ["FY26", "FY25", "FY24"]  # "note 1#" skipped


def test_unreadable_header_leaves_period_unset():
    page = layout([(130, [("A", 80), ("1.0", 392), ("2.0", 450)]), (145, [("B", 80), ("3.0", 392), ("4.0", 450)]),
                   (160, [("C", 80), ("5.0", 392), ("6.0", 450)])])
    assert [c.period for c in read_table(page).columns] == [None, None]


def test_no_table_on_prose_page():
    page = layout([(100, [("This", 80), ("is", 100), ("a", 110), ("paragraph", 160)])])
    assert read_table(page) is None


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_real_rhp_tables():
    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend

    with PyMuPDFBackend(RHP_PATH) as backend:
        balance, pnl, kpi = (read_table(backend.read_page(n - 1)) for n in (92, 94, 149))
    for table in (balance, pnl, kpi):
        assert [c.period for c in table.columns] == ["Jun-2026", "FY26", "FY25", "FY24"]
    assert balance.unit is Unit.MILLION and pnl.unit is Unit.MILLION
    total_assets = balance.find_rows(re.compile(r"^Total Assets$"))[0]
    assert total_assets.cells[1].value == Decimal("7824.98")
    pat_margin = kpi.find_rows(re.compile(r"PAT Margin"))[0]
    assert pat_margin.unit is Unit.PERCENT and pat_margin.cells[0].value == Decimal("-47.52")
