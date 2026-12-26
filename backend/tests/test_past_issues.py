"""The past-issue tables lead managers must print: read whole or not at all, and merged across documents."""

from datetime import date
from decimal import Decimal

import pytest

from capcheck.extract.past_issues import PastIssue, _change, company_key, merge, read_row

D = Decimal
ROW = ["1", "Alpha Pumps Limited*", "5,000.00", "250.00", "March 04, 2025", "262.50", "+4.10% [-1.20%]",
       "-6.52% [+2.00%]", "N.A."]


def issue(name="Alpha Pumps Limited", listed=date(2025, 3, 4), price="250", opening="262.5",
          change=("4.1", "-6.52", None), index=("-1.2", "2", None)):
    dec = lambda t: tuple(None if v is None else D(v) for v in t)  # noqa: E731
    return PastIssue(name, listed, D(price), D(opening), dec(change), dec(index), 1)


def test_a_complete_row_is_read_with_its_index():
    r = read_row(ROW, 9)
    assert (r.company, r.listed, r.issue_price, r.opening_price) == (
        "Alpha Pumps Limited", date(2025, 3, 4), D(250), D("262.50"))
    assert r.change == (D("4.10"), D("-6.52"), None) and r.index == (D("-1.20"), D("2.00"), None)


@pytest.mark.parametrize("cells", [
    [*ROW[:4], "", *ROW[5:]],  # no listing date
    [*ROW[:6], "", *ROW[7:]],  # a blank between figures: which days they belong to is not certain
    [*ROW[:6], "unclear", *ROW[7:]],
    ["1", "", *ROW[2:]],
])
def test_a_row_that_is_not_clear_is_left_out(cells):
    assert read_row(cells, 9) is None


def test_a_fall_is_not_a_blank_and_a_blank_is_not_zero():
    assert _change("(12.5%) [(3.1%)]") == (D("-12.5"), D("-3.1"))
    assert _change("-6.52% [-0.10%]") == (D("-6.52"), D("-0.10"))
    assert _change("Not Applicable") == _change("-") == (None, None)


def test_documents_are_merged_and_a_disagreement_is_dropped_and_reported():
    out, conflicts = merge([("a", issue()), ("b", issue(name="ALPHA PUMPS LTD")),
                            ("c", issue(change=("4.1", "-9.99", None))),
                            ("a", issue(name="Beta Foods Limited", change=("1", None, None))),
                            ("b", issue(name="Beta Foods Limited", change=("7", None, None)))])
    alpha = next(x for x, _ in out if company_key(x.company).startswith("alpha"))
    beta = next(x for x, _ in out if company_key(x.company).startswith("beta"))
    assert len(out) == 2
    assert alpha.change[1] == D("-6.52")  # two documents against one
    assert beta.change[0] is None and any("Beta" in c for c in conflicts)
