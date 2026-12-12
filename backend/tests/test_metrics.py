"""Engine tests on Tonbo Imaging figures from public sources (to be re-verified
against the RHP in the data pack)."""

from decimal import Decimal
from uuid import uuid4

from capcheck.engine import metrics as m
from capcheck.engine.metrics import Input

IPO = uuid4()
PRICE = Input(Decimal("700"))
SHARES = Input(Decimal("57282100"))


def test_issue_size_reconciles():
    r = m.issue_size_crore(IPO, Input(Decimal("12174046")), PRICE)
    assert r.exception is None
    assert m.check_identity("issue_size", r.result, Decimal("852.18")).ok


def test_market_cap_pure_ofs():
    post = m.post_issue_shares(IPO, SHARES, Input(Decimal("0")))
    assert post.result == Decimal("57282100")
    cap = m.market_cap_crore(IPO, Input(post.result), PRICE)
    assert m.check_identity("market_cap", cap.result, Decimal("4009.75")).ok


def test_sellers_sum_gap_is_flagged():
    check = m.check_identity("sellers_sum_vs_issue", Decimal("852.09"), Decimal("852.18"))
    assert not check.ok
    assert check.difference == Decimal("-0.09")


def test_margins_and_returns():
    pat = Input(Decimal("50.88"), period="FY26")
    rev = Input(Decimal("362.65"), period="FY26")
    margin = m.pat_margin(IPO, pat, rev)
    assert margin.result.quantize(Decimal("0.01")) == Decimal("14.03")
    assert margin.period == "FY26"
    assert margin.formula == "pat / revenue_from_operations * 100"


def test_pe_matches_public_figure():
    pe = m.price_to_earnings(IPO, PRICE, Input(Decimal("8.88")))
    assert pe.result.quantize(Decimal("0.1")) == Decimal("78.8")


def test_cash_conversion_negative():
    r = m.cash_conversion(IPO, Input(Decimal("-63.22"), period="FY26"), Input(Decimal("50.88"), period="FY26"))
    assert r.result < 0


def test_one_percent_holding_limit():
    r = m.holding_limit_amount_crore(IPO, SHARES, Input(Decimal("1")), PRICE)
    assert r.result.quantize(Decimal("0.01")) == Decimal("40.10")


def test_division_by_zero_is_an_exception_not_a_number():
    r = m.price_to_earnings(IPO, PRICE, Input(Decimal("0")))
    assert r.result is None
    assert r.exception == "division by zero"


def test_negative_denominator_is_flagged():
    r = m.return_on_net_worth(IPO, Input(Decimal("5"), period="FY26"), Input(Decimal("-10"), period="FY26"))
    assert r.result is None
    assert r.exception == "negative denominator"


def test_mixed_periods_are_not_compared():
    r = m.pat_margin(IPO, Input(Decimal("-17.74"), period="Q1FY27"), Input(Decimal("362.65"), period="FY26"))
    assert r.result is None
    assert r.exception.startswith("non-comparable periods")


def test_lineage_is_recorded():
    rid = uuid4()
    r = m.price_to_earnings(IPO, PRICE, Input(Decimal("8.88"), record_id=rid))
    assert rid in r.input_record_ids
