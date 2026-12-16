import os
import re
from decimal import Decimal

import pytest

from capcheck.domain.numbers import Unit
from capcheck.pdf.model import Page, Word, join_spaced_minus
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
    assert table.find_rows(re.compile("Exceptional"))[0].cells[0].value == 0  # dash means nil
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


def test_fiscal_year_headers_name_march_years():
    """"Fiscal 2026", "FY 2025", "Financial Year" over "2024": years to March 31, so FY26, FY25, FY24."""
    page = layout([(60, [("(in", 470), ("₹", 480), ("million)", 520)]),
                   (92, [("Financial", 560), ("Year", 590)]),
                   (104, [("Fiscal", 362), ("2026", 392), ("FY", 420), ("2025", 450), ("2024", 600)]),
                   (130, [("Revenue", 80), ("360.08", 392), ("3,626.48", 450), ("4,690.80", 600)]),
                   (145, [("Profit", 80), ("1.00", 392), ("2.00", 450), ("3.00", 600)]),
                   (160, [("Other", 80), ("income", 120), ("5.00", 392), ("6.00", 450), ("7.00", 600)])])
    table = read_table(page)
    assert [c.period for c in table.columns] == ["FY26", "FY25", "FY24"]
    assert not any(c.is_stub for c in table.columns)


def test_fy_year_tokens_name_march_years():
    page = layout([(104, [("FY2026", 392), ("FY25", 450), ("Fiscal2024", 600)]),
                   (130, [("Revenue", 80), ("1.0", 392), ("2.0", 450), ("3.0", 600)]),
                   (145, [("Profit", 80), ("1.0", 392), ("2.0", 450), ("3.0", 600)]),
                   (160, [("Other", 80), ("1.0", 392), ("2.0", 450), ("3.0", 600)])])
    assert [c.period for c in read_table(page).columns] == ["FY26", "FY25", "FY24"]


def test_spaced_minus_reads_as_a_negative_figure():
    """"Other income - 63.22": the minus is printed as its own word a space before the figure.
    It reads -63.22, never a nil dash and 63.22. A dash a column away is still a nil cell."""
    page = layout([*HEADER,
                   (130, [("Revenue", 80), ("360.08", 392), ("3,626.48", 450), ("4,690.80", 500), ("4,281.89", 550)]),
                   (145, [("Other", 80), ("income", 120), ("-", 360), ("63.22", 392), ("(12.10)", 450),
                          ("5.00", 500), ("7.00", 550)]),
                   (160, [("Exceptional", 90), ("items", 120), ("-", 392), ("-", 450), ("7.76", 500), ("4.05", 550)])])
    table = read_table(page)
    other = table.find_rows(re.compile("Other income"))[0]
    assert [c.value for c in other.cells] == [Decimal("-63.22"), Decimal("-12.10"), Decimal("5.00"), Decimal("7.00")]
    assert other.cells[0].text == "-63.22" and other.cells[0].bbox[0] == 354  # the box starts at the minus sign
    assert [c.value for c in table.find_rows(re.compile("Exceptional"))[0].cells][:2] == [0, 0]


def test_spaced_minus_is_not_a_range_dash():
    def words(texts: list[tuple[str, float]], line: int = 0) -> list[Word]:
        return [Word(t, (x, 100, x + 6 * len(t), 110), line) for t, x in texts]

    assert [w.text for w in join_spaced_minus(words([("income", 100), ("-", 140), ("63.22", 148)]))] == \
        ["income", "-63.22"]
    assert [w.text for w in join_spaced_minus(words([("2024", 100), ("-", 127), ("25", 135)]))] == ["2024", "-", "25"]
    assert [w.text for w in join_spaced_minus(words([("-", 100), ("63.22", 120)]))] == ["-", "63.22"]  # a column away
    assert [w.text for w in join_spaced_minus(words([("200,000", 100), ("-", 145), ("-", 154), ("200,000", 163)]))] == \
        ["200,000", "-", "-", "200,000"]  # two nil cells in running text
    assert [w.text for w in join_spaced_minus([*words([("-", 100)]), *words([("63.22", 108)], line=1)])] == \
        ["-", "63.22"]  # not on the same line
