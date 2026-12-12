from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.records import ComplianceStatus as S
from capcheck.policy.engine import Policy, PolicyFacts, evaluate, load_policy

IPO = uuid4()

# Tonbo Imaging, public figures. Bank-side inputs (existing holding, group exposure,
# proposed allotment) are illustrative test values, not data from the exposure book.
TONBO = PolicyFacts(
    rating=None,
    market_cap_crore=Decimal("4009.75"),
    free_float_pct=Decimal("85.44"),
    annual_pat_crore={"FY24": Decimal("68.54"), "FY25": Decimal("72.76"), "FY26": Decimal("50.88")},
    stub_pat_crore={"Q1FY27": Decimal("-17.74")},
    post_issue_shares=Decimal("57282100"),
    price=Decimal("700"),
    bank_existing_shares=Decimal("0"),
    proposed_allotment_crore=Decimal("25"),
    group_existing_exposure_crore=Decimal("10"),
    acquisition_price=Decimal("700"),
)


def by_rule(result):
    return {t.rule_id: t for t in result.tests}


def test_tonbo_public_data():
    result = evaluate(IPO, TONBO)
    t = by_rule(result)
    assert t["min_market_cap"].status is S.PASS
    assert t["min_free_float"].status is S.PASS
    assert t["profitability_3y"].status is S.CONDITIONAL  # Jun-26 stub loss
    assert t["rating_floor"].status is S.MANUAL_REVIEW  # rating comes from the data pack
    assert t["stop_loss_5pct"].status is S.CONDITIONAL
    assert "665.00" in t["stop_loss_5pct"].actual
    assert t["bank_holding_lt_1pct"].status is S.PASS
    assert t["bank_holding_lt_1pct"].headroom_crore.quantize(Decimal("0.01")) == Decimal("15.10")
    assert t["group_industry_cap"].headroom_crore == Decimal("15")


def test_unconfirmed_policy_blocks_conclusion():
    result = evaluate(IPO, TONBO)
    assert result.conclusion.startswith("blocked")


def test_binding_limit_is_smallest_headroom():
    facts = replace(TONBO, group_existing_exposure_crore=Decimal("30"))  # group headroom 5 < holding 15.10
    result = evaluate(IPO, facts)
    assert result.binding_rule == "group_industry_cap"
    assert by_rule(result)["group_industry_cap"].binding


@pytest.mark.parametrize(
    ("allotment", "status"),
    [(Decimal("40.09"), S.PASS), (Decimal("40.10"), S.FAIL), (Decimal("45"), S.FAIL)],
)
def test_holding_limit_boundary(allotment, status):
    t = by_rule(evaluate(IPO, replace(TONBO, proposed_allotment_crore=allotment)))
    assert t["bank_holding_lt_1pct"].status is status


@pytest.mark.parametrize(
    ("cap", "status"),
    [(Decimal("1999.99"), S.FAIL), (Decimal("2000"), S.PASS), (Decimal("2000.01"), S.PASS)],
)
def test_market_cap_boundary(cap, status):
    assert by_rule(evaluate(IPO, replace(TONBO, market_cap_crore=cap)))["min_market_cap"].status is status


@pytest.mark.parametrize(
    ("rating", "outlook", "status"),
    [
        ("CRISIL BBB-", "Stable", S.PASS),
        ("ICRA A+", "Stable", S.PASS),
        ("CARE BB+", "Stable", S.FAIL),
        ("BBB", "Negative", S.CONDITIONAL),
        ("BBB", None, S.MANUAL_REVIEW),
        ("XYZ", "Stable", S.MANUAL_REVIEW),
    ],
)
def test_rating_floor(rating, outlook, status):
    facts = replace(TONBO, rating=rating, rating_outlook=outlook)
    assert by_rule(evaluate(IPO, facts))["rating_floor"].status is status


def test_loss_year_fails_profitability():
    facts = replace(TONBO, annual_pat_crore={"FY24": Decimal("1"), "FY25": Decimal("-2"), "FY26": Decimal("3")})
    assert by_rule(evaluate(IPO, facts))["profitability_3y"].status is S.FAIL


def test_missing_inputs_never_pass():
    result = evaluate(IPO, PolicyFacts())
    assert all(t.status is S.MANUAL_REVIEW for t in result.tests)


def test_stop_loss_after_listing():
    t = by_rule(evaluate(IPO, replace(TONBO, current_price=Decimal("660"))))
    assert t["stop_loss_5pct"].status is S.FAIL


def test_confirmed_policy_gives_conclusion():
    base = load_policy()
    confirmed = Policy(base.version, base.source, "checker-1", base.rules, base.limits)
    facts = replace(TONBO, rating="BBB", rating_outlook="Stable", stub_pat_crore={})
    result = evaluate(IPO, facts, confirmed)
    assert result.conclusion == "conditional: reviewer decision required"  # stop-loss is a monitor


def test_cme_limits_are_marked_draft():
    assert all(limit["status"] == "draft_verify_with_compliance" for limit in load_policy().limits)
