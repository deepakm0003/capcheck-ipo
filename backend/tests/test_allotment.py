from decimal import Decimal

import pytest
from pydantic import ValidationError

from capcheck.engine.allotment import LimitsBook, evaluate_limits, plan_allotment
from capcheck.engine.working import build_working
from capcheck.policy.engine import load_policy
from tests.test_working import IPO, fld, metric, tonbo_like

RULES = load_policy().rules


def structure(*extra):
    return tonbo_like(fld("qib_portion_pct", "50", unit="percent"),
                      fld("anchor_portion_pct_of_qib", "60", unit="percent"),
                      fld("min_bid_lot", "21", unit="count"), *extra)


def test_full_book_is_offer_less_anchor_and_employee_portions():
    w = build_working(IPO, structure())
    assert metric(w, "net_offer_shares").result == Decimal("12160046")  # 12,174,046 - 14,000
    assert metric(w, "qib_portion_shares").result == Decimal("6080023")
    assert metric(w, "anchor_portion_shares").result == Decimal("3648013.8")
    assert metric(w, "full_book_shares").result == Decimal("8512032.2")
    assert metric(w, "full_book").result.quantize(Decimal("0.000001")) == Decimal("595.842254")


def test_full_book_needs_the_structure_from_the_rhp():
    w = build_working(IPO, tonbo_like())
    fb = metric(w, "full_book")
    assert fb.result is None and "QIB and anchor portions" in fb.exception


def test_reg_6_2_book_uses_its_own_qib_share():
    w = build_working(IPO, structure(fld("qib_portion_pct", "75", unit="percent")))
    assert metric(w, "anchor_portion_shares").result == Decimal("12160046") * Decimal("0.45")


def test_allotment_scenarios_round_down_to_whole_lots():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=Decimal("500"), times=[Decimal(25), Decimal(50)],
                          existing_shares=Decimal(0))
    s25 = plan.scenarios[0]
    assert s25.expected_allotment_crore == Decimal(20)
    # 20 cr / 700 = 285,714.28 shares = 13,605.4 lots of 21 -> 13,605 lots
    assert s25.lots == Decimal(13605) and s25.shares == Decimal(285705)
    assert s25.value_crore == Decimal("19.99935")
    assert s25.face_value_lakh == Decimal("5.7141")
    assert s25.holding_ok is True  # 285,705 of 57,282,100 shares is about 0.50%
    assert plan.largest_expected_allotment_crore == s25.value_crore  # lowest multiple sets the test
    assert plan.within_full_book is True
    assert plan.stop_loss_per_share == Decimal("35.00") and plan.stop_loss_trigger_price == Decimal("665.00")
    assert plan.holding_limit_shares == Decimal("572821")


def test_holding_limit_fails_when_the_allotment_is_too_large():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=Decimal("500"), times=[Decimal(5)],
                          existing_shares=Decimal(0))
    assert plan.scenarios[0].holding_ok is False  # 100 cr is about 2.5% of the company


def test_application_above_the_full_book_is_flagged():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=Decimal("600"), times=None, existing_shares=None)
    assert plan.within_full_book is False
    assert [s.times for s in plan.scenarios] == [25, 50, 75, 100]
    assert plan.scenarios[0].holding_ok is None  # existing holding unknown: no verdict


def test_no_application_no_scenarios():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=None, times=None, existing_shares=None)
    assert plan.scenarios == [] and plan.largest_expected_allotment_crore is None


BOOK = {
    "as_of": "2026-09-30", "net_worth_crore": "1000", "capital_and_reserves_crore": "1200",
    "lines": [
        {"id": "dcme", "name": "Direct capital market exposure", "kind": "regulatory",
         "basis": "capital_and_reserves", "pct": "20", "current_exposure_crore": "100"},
        {"id": "single_scrip", "name": "Single scrip", "kind": "internal", "basis": "net_worth", "pct": "10",
         "current_exposure_crore": "0", "applies_to": "mainboard"},
        {"id": "sme_ipo", "name": "SME IPO", "kind": "internal", "basis": "net_worth", "pct": "1.5",
         "current_exposure_crore": "0", "applies_to": "sme"},
        {"id": "borrower", "name": "Single borrower", "kind": "regulatory", "basis": "capital_funds", "pct": "10",
         "current_exposure_crore": "0"},
    ],
}


def test_limits_table():
    rows = {r.id: r for r in evaluate_limits(LimitsBook(**BOOK), Decimal("120"), "mainboard")}
    assert rows["dcme"].limit_crore == Decimal(240) and rows["dcme"].available_crore == Decimal(140)
    assert rows["dcme"].after_application_crore == Decimal(20) and rows["dcme"].status == "pass"
    assert rows["single_scrip"].status == "fail" and rows["single_scrip"].after_application_crore == Decimal(-20)
    assert rows["sme_ipo"].status == "not_applicable"
    assert rows["borrower"].status == "manual_review"  # capital funds not in the book


def test_limits_need_an_application_and_a_book():
    assert evaluate_limits(None, Decimal(1), "mainboard") == []
    rows = evaluate_limits(LimitsBook(**BOOK), None, "mainboard")
    assert {r.status for r in rows if r.id != "sme_ipo"} == {"manual_review"}


def test_limits_book_rejects_bad_lines():
    with pytest.raises(ValidationError):
        LimitsBook(lines=[{"id": "x", "name": "x", "kind": "internal", "basis": "net_worth", "pct": "150"}])
    with pytest.raises(ValidationError):
        LimitsBook(lines=[{"id": "Bad Id", "name": "x", "kind": "internal", "basis": "net_worth", "pct": "1"}])


def test_statutory_limit_is_30pct_of_the_lesser_paid_up_base():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=Decimal("595"), times=[Decimal(25)],
                          existing_shares=Decimal(0))
    assert plan.company_paid_up_crore == Decimal("11.45642")  # 5,72,82,100 shares x ₹2
    assert plan.statutory_limit_crore == Decimal("3.436926")
    assert plan.statutory_limit_basis == "30% of the company's paid-up capital"
    s = plan.scenarios[0]
    assert s.paid_up_value_crore == Decimal("0.067998") and s.statutory_ok is True
    # The bank's own capital and reserves binds when it is the smaller base.
    small = plan_allotment(IPO, w, RULES, application_crore=Decimal("595"), times=[Decimal(25)],
                           existing_shares=Decimal(0), bank_capital_and_reserves_crore=Decimal("0.2"))
    assert small.statutory_limit_crore == Decimal("0.06")
    assert small.statutory_limit_basis == "30% of the bank's paid-up capital and reserves"
    assert small.scenarios[0].statutory_ok is False
    # Existing holdings count towards the limit.
    held = plan_allotment(IPO, w, RULES, application_crore=Decimal("595"), times=[Decimal(25)],
                          existing_shares=Decimal(17_000_000))
    assert held.scenarios[0].statutory_ok is False


def test_cost_of_funds_while_bid_money_is_blocked():
    w = build_working(IPO, structure())
    plan = plan_allotment(IPO, w, RULES, application_crore=Decimal("595"), times=None, existing_shares=None,
                          days_blocked=Decimal(3), cost_of_funds_pct=Decimal("6.75"))
    assert plan.cost_of_funds_crore.quantize(Decimal("0.00000001")) == Decimal("0.33010274")
    none = plan_allotment(IPO, w, RULES, application_crore=Decimal("595"), times=None, existing_shares=None)
    assert none.cost_of_funds_crore is None
