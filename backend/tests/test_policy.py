from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.records import ComplianceStatus as S
from capcheck.policy.engine import PolicyFacts, confirm, evaluate, fy_number, load_policy
from capcheck.policy.limits import cme_limits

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
    assert t["stop_loss_5pct"].status is S.MONITORING  # no listed price yet: shown, not counted
    assert "665.00" in t["stop_loss_5pct"].actual
    assert result.monitoring == ("stop_loss_5pct",)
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


def test_profitability_needs_consecutive_years():
    """FY23, FY25, FY26 is not three financial years: the rule has missing data, not a pass."""
    gap = replace(TONBO, annual_pat_crore={"FY23": Decimal("1"), "FY25": Decimal("2"), "FY26": Decimal("3")},
                  stub_pat_crore={})
    t = by_rule(evaluate(IPO, gap))["profitability_3y"]
    assert t.status is S.MANUAL_REVIEW
    assert "consecutive" in t.reason and "FY23, FY25, FY26" in t.reason
    # Four years with the oldest missing its neighbour still pass on the last three.
    four = replace(gap, annual_pat_crore={"FY22": Decimal("1"), "FY24": Decimal("1"), "FY25": Decimal("2"),
                                          "FY26": Decimal("3")})
    assert by_rule(evaluate(IPO, four))["profitability_3y"].status is S.PASS
    # Keys are read as financial years whatever order the dict has, and FY2026 is FY26.
    mixed = replace(gap, annual_pat_crore={"FY26": Decimal("3"), "FY2024": Decimal("1"), "FY25": Decimal("2")})
    assert by_rule(evaluate(IPO, mixed))["profitability_3y"].actual == "FY2024: 1.00; FY25: 2.00; FY26: 3.00"
    assert fy_number("Jun-2026") is None and fy_number("FY 24") == 2024


def test_missing_inputs_never_pass():
    result = evaluate(IPO, PolicyFacts())
    assert all(t.status is S.MANUAL_REVIEW for t in result.tests)


def test_stop_loss_after_listing():
    t = by_rule(evaluate(IPO, replace(TONBO, current_price=Decimal("660"))))
    assert t["stop_loss_5pct"].status is S.FAIL
    assert by_rule(evaluate(IPO, replace(TONBO, current_price=Decimal("666"))))["stop_loss_5pct"].status is S.PASS


def test_stop_loss_before_listing_is_a_monitoring_item_not_a_pass():
    t = by_rule(evaluate(IPO, TONBO))["stop_loss_5pct"]
    assert t.status is S.MONITORING and t.status is not S.PASS
    assert t.actual == "trigger price 665.00" and "after listing" in t.reason
    # Without an acquisition price there is nothing to monitor either: input needed.
    assert by_rule(evaluate(IPO, replace(TONBO, acquisition_price=None)))["stop_loss_5pct"].status is S.MANUAL_REVIEW


CLEAN = replace(TONBO, rating="CRISIL A", rating_outlook="Stable", stub_pat_crore={})  # every rule can pass
CONFIRMED = confirm(load_policy(), "checker.1", datetime(2026, 12, 17, 9, 0, tzinfo=UTC))


def test_unconfirmed_policy_blocks_even_a_clean_ipo():
    assert evaluate(IPO, CLEAN).conclusion == "blocked: policy rules not yet confirmed by a checker"


def test_confirmed_clean_ipo_passes_every_check():
    """The happy path: a checker has confirmed the rules, every rule passes, the stop-loss is a
    monitoring item until listing, and the conclusion is "all checks passed"."""
    result = evaluate(IPO, CLEAN, CONFIRMED)
    assert result.conclusion == "all checks passed"
    assert result.monitoring == ("stop_loss_5pct",)
    assert {t.rule_id for t in result.tests if t.status is S.PASS} == {
        "rating_floor", "min_market_cap", "profitability_3y", "min_free_float", "bank_holding_lt_1pct",
        "group_industry_cap"}
    assert CONFIRMED.confirmed and CONFIRMED.confirmed_by == "checker.1"
    assert load_policy().confirmed_by is None  # the file itself is untouched


def test_tonbo_with_confirmed_policy_is_conditional_on_the_stub_loss():
    """Tonbo's June 2026 stub is a loss, so profitability stays a reviewer's decision."""
    result = evaluate(IPO, replace(TONBO, rating="CRISIL A", rating_outlook="Stable"), CONFIRMED)
    assert result.conclusion == "conditional: reviewer decision required"
    assert by_rule(result)["profitability_3y"].status is S.CONDITIONAL


def test_confirmed_policy_with_a_breach_is_a_breach():
    result = evaluate(IPO, replace(CLEAN, market_cap_crore=Decimal("1500")), CONFIRMED)
    assert result.conclusion == "breach"


def test_cme_limits_are_marked_draft():
    assert all(limit["status"] == "draft_verify_with_compliance" for limit in load_policy().limits)
    assert [x["exposure_input"] for x in load_policy().limits] == ["cme_aggregate_exposure_crore",
                                                                   "cme_direct_exposure_crore"]


def test_cme_limits_headroom_and_breach():
    policy = load_policy()
    exposures = {"cme_aggregate_exposure_crore": Decimal("300"), "cme_direct_exposure_crore": Decimal("150")}
    res = {r.id: r for r in cme_limits(policy, Decimal("1000"), exposures, Decimal("50"))}
    agg, direct = res["cme_aggregate"], res["cme_direct"]
    assert (agg.limit_crore, agg.available_crore, agg.after_application_crore, agg.status) == (400, 100, 50, "pass")
    assert (direct.limit_crore, direct.available_crore, direct.after_application_crore) == (200, 50, 0)
    assert direct.status == "pass"  # exactly at the limit is within it
    assert agg.basis == "Tier 1 capital" and agg.kind == "regulatory" and "Compliance" in agg.clause
    breach = {r.id: r for r in cme_limits(policy, Decimal("1000"), exposures, Decimal("50.01"))}
    assert breach["cme_direct"].status == "fail" and breach["cme_direct"].after_application_crore == Decimal("-0.01")
    assert breach["cme_aggregate"].status == "pass"


def test_cme_limits_never_pass_without_their_inputs():
    policy = load_policy()
    no_capital = cme_limits(policy, None, {"cme_aggregate_exposure_crore": Decimal("1")}, Decimal("1"))
    assert all(r.status == "manual_review" and "Tier 1" in r.reason for r in no_capital)
    no_exposure = {r.id: r for r in cme_limits(policy, Decimal("1000"), {}, Decimal("1"))}
    assert no_exposure["cme_direct"].status == "manual_review"
    assert "cme_direct_exposure_crore" in no_exposure["cme_direct"].reason
    no_application = cme_limits(policy, Decimal("1000"), {"cme_aggregate_exposure_crore": Decimal("1"),
                                                          "cme_direct_exposure_crore": Decimal("1")}, None)
    assert all(r.status == "manual_review" for r in no_application)
