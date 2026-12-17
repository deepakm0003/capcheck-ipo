"""Application, expected allotment and the bank's exposure limits.

Three calculations the desk makes for every IPO, done in code from verified fields and the
analyst's inputs:

- Allotment scenarios: for an application amount, the allotment expected if the QIB book is
  oversubscribed N times, rounded down to whole lots as the registrar allots, with the face
  value of those shares and their share of the post-issue capital. The bank-holding limit is
  tested on each scenario.
- Stop-loss: the price drop that triggers an exit review, per share.
- Statutory shareholding limit: the bank's holding, at paid-up (face) value, against 30% of the
  company's paid-up capital or 30% of the bank's own paid-up capital and reserves, whichever is
  less (Banking Regulation Act, 1949, section 19(2)).
- Cost of funds: what the application costs while the bid money is blocked, from the analyst's
  annual cost-of-funds rate and the days from issue close to refund.
- Limits table: each regulatory and internal limit from the bank's limits book (a percentage
  of net worth, of paid-up capital and reserves, or of capital funds), with the current
  exposure, the room left, and whether this application fits.

- Actual subscription: when the analyst uploads the NSE bid details page (saved while the
  issue is open), the QIB times subscribed it prints, once checked against shares bid / shares
  offered, gives one more row, "actual, as of" the page's time stamp, next to the scenarios.

The oversubscription multiples are scenarios the analyst chooses, not forecasts; the actual row
is the book as it stood when the page was saved, and changes until the issue closes. Nothing
here suggests an amount to bid: the application amount is the analyst's input, and each limit
is reported as the room it leaves.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from capcheck.domain.records import CalculatedMetric, ExtractedField, SourceRef
from capcheck.engine import metrics as m
from capcheck.engine.metrics import Input
from capcheck.engine.working import Working, usable

LAKH = Decimal(10) ** 5
DAYS_IN_YEAR = Decimal(365)
DEFAULT_TIMES = (Decimal(25), Decimal(50), Decimal(75), Decimal(100))
STATUTORY_HOLDING_PCT = Decimal(30)
STATUTORY_CLAUSE = "Banking Regulation Act, 1949, section 19(2)"


# --- Allotment scenarios ----------------------------------------------------------------


class Scenario(BaseModel):
    times: Decimal
    expected_allotment_crore: Decimal | None  # application / times
    shares: Decimal | None  # whole lots only
    lots: Decimal | None
    value_crore: Decimal | None  # shares x price
    face_value_lakh: Decimal | None  # shares x face value
    pct_of_post_issue: Decimal | None
    holding_pct: Decimal | None  # existing + allotted, % of post-issue shares
    holding_ok: bool | None  # below the policy's holding limit
    paid_up_value_crore: Decimal | None = None  # (existing + allotted) x face value
    statutory_ok: bool | None = None  # within the statutory 30% limit
    metrics: list[CalculatedMetric] = []


class CategorySubscription(BaseModel):
    category: str
    offered_shares: Decimal | None
    bid_shares: Decimal | None
    times: Decimal | None
    confirmed: bool  # the times figure is verified (checked against bid / offered) or reviewed
    source: SourceRef | None = None


class SubscriptionStatus(BaseModel):
    """The book as the NSE bid details page showed it when it was saved."""

    as_of: str | None  # the page's own stamp, else the browser's print time
    as_of_basis: str | None
    file_name: str | None
    categories: list[CategorySubscription]
    qib_times: Decimal | None  # confirmed only: what the actual allotment row uses
    qib_times_record_id: UUID | None = None


# (category, offered field, bid field, times field), in the order NSE prints them
SUBSCRIPTION_FIELDS = (
    ("QIB (net of anchor)", "qib_shares_net_of_anchor", "qib_shares_bid", "subscription_times_qib"),
    ("NII", "nii_shares", "nii_shares_bid", "subscription_times_nii"),
    ("NII above 10 lakh", "nii_big_shares", "nii_big_shares_bid", "subscription_times_nii_big"),
    ("NII 2 to 10 lakh", "nii_small_shares", "nii_small_shares_bid", "subscription_times_nii_small"),
    ("Retail", "retail_shares", "retail_shares_bid", "subscription_times_retail"),
    ("Employees", "employee_reservation_shares", "employee_shares_bid", "subscription_times_employee"),
    ("Total", "total_issue_shares_ex_anchor", "total_shares_bid", "subscription_times_total"),
)


def subscription_status(fields: Sequence[ExtractedField]) -> SubscriptionStatus | None:
    """None until a bid details page has been read. A times figure no check confirmed is shown,
    marked unconfirmed, but never used for the actual allotment row."""
    by = {f.field: f for f in fields if f.period is None}
    if not any(t in by for *_, t in SUBSCRIPTION_FIELDS):
        return None

    def num(name: str) -> Decimal | None:
        f = by.get(name)
        return f.value if f is not None and isinstance(f.value, Decimal) else None

    cats = []
    for category, offered, bid, times in SUBSCRIPTION_FIELDS:
        t = by.get(times)
        if t is None:
            continue
        cats.append(CategorySubscription(category=category, offered_shares=num(offered), bid_shares=num(bid),
                                         times=num(times), confirmed=usable(t), source=t.source))
    as_of = basis = None
    for name, label in (("subscription_as_of", "the page's own time stamp"),
                        ("page_saved_at", "the time the page was saved (browser print header)")):
        f = by.get(name)
        if f is not None and isinstance(f.value, str):
            as_of, basis = f.value, label + ("" if usable(f) else ", not yet confirmed")
            break
    qib = by.get("subscription_times_qib")
    ok = qib is not None and usable(qib) and isinstance(qib.value, Decimal) and qib.value > 0
    return SubscriptionStatus(
        as_of=as_of, as_of_basis=basis, file_name=qib.source.file_name if qib and qib.source else None,
        categories=cats, qib_times=qib.value if ok else None, qib_times_record_id=qib.id if ok else None)


class AllotmentPlan(BaseModel):
    application_crore: Decimal | None
    full_book_crore: Decimal | None
    within_full_book: bool | None  # an application above the full book cannot be allotted in full
    application_shares: Decimal | None
    application_pct_of_post_issue: Decimal | None
    holding_limit_pct: Decimal | None
    holding_limit_shares: Decimal | None
    stop_loss_pct: Decimal | None
    stop_loss_per_share: Decimal | None
    stop_loss_trigger_price: Decimal | None
    scenarios: list[Scenario]
    largest_expected_allotment_crore: Decimal | None  # the lowest multiple: what limits are tested on
    company_paid_up_crore: Decimal | None = None  # post-issue shares x face value
    statutory_limit_pct: Decimal = STATUTORY_HOLDING_PCT
    statutory_limit_crore: Decimal | None = None  # the lesser of the two 30% limits, at paid-up value
    statutory_limit_basis: str | None = None
    statutory_clause: str = STATUTORY_CLAUSE
    days_blocked: Decimal | None = None
    cost_of_funds_pct: Decimal | None = None
    cost_of_funds_crore: Decimal | None = None  # application x rate x days / 365
    gaps: list[str]
    metrics: list[CalculatedMetric] = []
    subscription: SubscriptionStatus | None = None
    actual: Scenario | None = None  # the allotment at the QIB times NSE showed, as of its time stamp


def _metric(w: Working, name: str) -> CalculatedMetric | None:
    return next((x for x in w.metrics if x.metric == name), None)


def _rule_param(policy_rules: Sequence[dict], kind: str, key: str) -> Decimal | None:
    rule = next((r for r in policy_rules if r["kind"] == kind), None)
    return Decimal(str(rule["params"][key])) if rule else None


def plan_allotment(ipo_id: UUID, w: Working, policy_rules: Sequence[dict], *,
                   application_crore: Decimal | None, times: Sequence[Decimal] | None,
                   existing_shares: Decimal | None,
                   bank_capital_and_reserves_crore: Decimal | None = None,
                   days_blocked: Decimal | None = None,
                   cost_of_funds_pct: Decimal | None = None,
                   subscription: SubscriptionStatus | None = None) -> AllotmentPlan:
    price, post = w.inputs.get("price"), w.inputs.get("post_offer_shares")
    lot, fv = w.inputs.get("min_bid_lot"), w.inputs.get("face_value")
    full_book = _metric(w, "full_book")
    full_book_crore = full_book.result if full_book else None
    gaps = [f"{name}: not verified" for name, i in
            (("price", price), ("post-offer shares", post), ("bid lot", lot), ("face value", fv)) if i is None]
    out: list[CalculatedMetric] = []

    hold_pct = _rule_param(policy_rules, "holding_limit", "max_pct")
    loss_pct = _rule_param(policy_rules, "stop_loss", "loss_pct")
    hold_shares = post.value * hold_pct / m.HUNDRED if post and hold_pct is not None else None

    stop = trigger = None
    if price and loss_pct is not None:
        sl = m.calculate(ipo_id=ipo_id, metric="stop_loss_per_share", unit="INR",
                         formula="price * stop_loss_pct / 100",
                         inputs={"price": price, "stop_loss_pct": Input(loss_pct)},
                         fn=lambda v: v["price"] * v["stop_loss_pct"] / m.HUNDRED)
        out.append(sl)
        stop, trigger = sl.result, price.value - sl.result

    # Statutory limit: 30% of the company's paid-up capital, or of the bank's own paid-up
    # capital and reserves, whichever is less. Both sides are at paid-up (face) value.
    paid_up = stat_limit = stat_basis = None
    if post and fv:
        pu = m.calculate(ipo_id=ipo_id, metric="company_paid_up_capital", unit="INR crore",
                         formula="post_offer_shares * face_value / 1e7",
                         inputs={"post_offer_shares": post, "face_value": fv},
                         fn=lambda v: v["post_offer_shares"] * v["face_value"] / m.CRORE)
        out.append(pu)
        paid_up = pu.result
        stat_inputs = {"company_paid_up_capital": Input(paid_up), "statutory_pct": Input(STATUTORY_HOLDING_PCT)}
        formula = "company_paid_up_capital * statutory_pct / 100"
        stat_basis = "30% of the company's paid-up capital"
        if bank_capital_and_reserves_crore is not None:
            stat_inputs["bank_capital_and_reserves"] = Input(bank_capital_and_reserves_crore)
            formula = "min(company_paid_up_capital, bank_capital_and_reserves) * statutory_pct / 100"
            if bank_capital_and_reserves_crore < paid_up:
                stat_basis = "30% of the bank's paid-up capital and reserves"
        sl_ = m.calculate(ipo_id=ipo_id, metric="statutory_holding_limit", unit="INR crore", formula=formula,
                          inputs=stat_inputs,
                          fn=lambda v: min(v["company_paid_up_capital"],
                                           v.get("bank_capital_and_reserves", v["company_paid_up_capital"]))
                          * v["statutory_pct"] / m.HUNDRED)
        out.append(sl_)
        stat_limit = sl_.result
    else:
        gaps.append("statutory 30% limit: post-offer shares or face value not verified")

    cof = None
    if application_crore is not None and days_blocked is not None and cost_of_funds_pct is not None:
        c = m.calculate(ipo_id=ipo_id, metric="cost_of_funds", unit="INR crore",
                        formula="application_crore * cost_of_funds_pct / 100 * days_blocked / 365",
                        inputs={"application_crore": Input(application_crore),
                                "cost_of_funds_pct": Input(cost_of_funds_pct), "days_blocked": Input(days_blocked)},
                        fn=lambda v: v["application_crore"] * v["cost_of_funds_pct"] / m.HUNDRED
                        * v["days_blocked"] / DAYS_IN_YEAR)
        out.append(c)
        cof = c.result

    app_shares = app_pct = within = None
    if application_crore is not None and price:
        app_shares = application_crore * m.CRORE / price.value
        app_pct = app_shares / post.value * m.HUNDRED if post else None
        within = application_crore <= full_book_crore if full_book_crore is not None else None
        if within is None:
            gaps.append("full book: not available, so the application cannot be checked against it")

    def scenario(t: Decimal, times_input: Input) -> Scenario:
        allot = m.calculate(ipo_id=ipo_id, metric="expected_allotment", unit="INR crore",
                            # an undersubscribed book (under 1x) allots the application in full
                            formula="application_crore / max(times_subscribed, 1)",
                            inputs={"application_crore": Input(application_crore), "times_subscribed": times_input},
                            fn=lambda v: m._div(v["application_crore"], max(v["times_subscribed"], Decimal(1))))
        s = Scenario(times=t, expected_allotment_crore=allot.result, shares=None, lots=None, value_crore=None,
                     face_value_lakh=None, pct_of_post_issue=None, holding_pct=None, holding_ok=None,
                     metrics=[allot])
        if allot.result is not None and price and lot and lot.value > 0:
            lots = (allot.result * m.CRORE / price.value / lot.value).to_integral_value(ROUND_FLOOR)
            shares = lots * lot.value
            s.lots, s.shares = lots, shares
            s.metrics.append(m.calculate(
                ipo_id=ipo_id, metric="allotted_shares", unit="shares",
                formula="floor(expected_allotment * 1e7 / price / lot) * lot",
                inputs={"expected_allotment": Input(allot.result), "price": price, "lot": lot},
                fn=lambda v: (v["expected_allotment"] * m.CRORE / v["price"] / v["lot"])
                .to_integral_value(ROUND_FLOOR) * v["lot"]))
            s.value_crore = shares * price.value / m.CRORE
            if fv:
                s.face_value_lakh = shares * fv.value / LAKH
            if post and post.value > 0:
                s.pct_of_post_issue = shares / post.value * m.HUNDRED
                if existing_shares is not None and hold_pct is not None:
                    s.holding_pct = (existing_shares + shares) / post.value * m.HUNDRED
                    s.holding_ok = s.holding_pct < hold_pct
            if fv and existing_shares is not None and stat_limit is not None:
                s.paid_up_value_crore = (existing_shares + shares) * fv.value / m.CRORE
                s.statutory_ok = s.paid_up_value_crore <= stat_limit
        return s

    scenarios: list[Scenario] = []
    if application_crore is not None:
        scenarios = [scenario(Decimal(t), Input(Decimal(t))) for t in (times or DEFAULT_TIMES)]
    actual = None
    if application_crore is not None and subscription is not None and subscription.qib_times is not None:
        actual = scenario(subscription.qib_times, Input(subscription.qib_times, subscription.qib_times_record_id))
    elif subscription is not None and subscription.qib_times is None:
        gaps.append("actual subscription: the QIB times on the bid details page is not confirmed yet")

    # Limits are tested on the largest expected allotment: the lowest multiple, the actual
    # subscription included when it is lower than every scenario.
    rows = [*scenarios, *([actual] if actual else [])]
    largest = min(rows, key=lambda s: s.times).value_crore if rows else None
    return AllotmentPlan(
        application_crore=application_crore, full_book_crore=full_book_crore, within_full_book=within,
        application_shares=app_shares, application_pct_of_post_issue=app_pct,
        holding_limit_pct=hold_pct, holding_limit_shares=hold_shares,
        stop_loss_pct=loss_pct, stop_loss_per_share=stop, stop_loss_trigger_price=trigger,
        scenarios=scenarios, largest_expected_allotment_crore=largest,
        company_paid_up_crore=paid_up, statutory_limit_crore=stat_limit, statutory_limit_basis=stat_basis,
        days_blocked=days_blocked, cost_of_funds_pct=cost_of_funds_pct, cost_of_funds_crore=cof,
        gaps=gaps, metrics=out, subscription=subscription, actual=actual,
    )


# --- Limits book --------------------------------------------------------------------------

Basis = Literal["net_worth", "capital_and_reserves", "capital_funds"]
BASIS_LABEL = {
    "net_worth": "net worth",
    "capital_and_reserves": "paid-up capital and reserves",
    "capital_funds": "capital funds (Tier I + Tier II)",
}


class LimitLine(BaseModel):
    """One limit as the bank's limits book states it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=60, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["regulatory", "internal"]
    basis: Basis
    pct: Decimal = Field(gt=0, le=100)
    current_exposure_crore: Decimal | None = Field(default=None, ge=0)
    applies_to: Literal["all", "mainboard", "sme"] = "all"
    clause: str | None = Field(default=None, max_length=200)


HOLDING_GROUPS = {"existing_equity": "Existing equity", "mainboard_ipo": "Main board IPOs", "sme_ipo": "SME IPOs"}


class Holding(BaseModel):
    """One position behind the current exposure, as the bank's portfolio statement lists it
    (the IC note's "portfolio tentative exposure" table)."""

    model_config = ConfigDict(extra="forbid")

    group: Literal["existing_equity", "mainboard_ipo", "sme_ipo"]
    name: str = Field(min_length=1, max_length=120)
    amount_crore: Decimal = Field(ge=0)


class LimitsBook(BaseModel):
    """The bank's capital base and limits, as of a date. An analyst input, kept outside the
    code because the figures are the bank's own."""

    model_config = ConfigDict(extra="forbid")

    as_of: date | None = None
    source: str | None = Field(default=None, max_length=200)
    net_worth_crore: Decimal | None = Field(default=None, gt=0)
    capital_and_reserves_crore: Decimal | None = Field(default=None, gt=0)
    capital_funds_crore: Decimal | None = Field(default=None, gt=0)
    lines: list[LimitLine] = Field(default_factory=list, max_length=40)
    holdings: list[Holding] = Field(default_factory=list, max_length=80)
    # Which limit's current exposure each holdings sum makes up, e.g. {"cme_direct": "total",
    # "mainboard_total": "mainboard_ipo"}. Stated by the book, never guessed: other limits
    # (aggregate exposure, borrower limits) count more than these positions.
    holdings_reconcile: dict[str, Literal["total", "existing_equity", "mainboard_ipo", "sme_ipo"]] = Field(
        default_factory=dict, max_length=20)


class LimitResult(BaseModel):
    id: str
    name: str
    kind: str
    basis: str
    pct: Decimal
    base_crore: Decimal | None
    limit_crore: Decimal | None
    current_exposure_crore: Decimal | None
    available_crore: Decimal | None
    application_crore: Decimal | None
    after_application_crore: Decimal | None
    status: Literal["pass", "fail", "manual_review", "not_applicable"]
    reason: str
    clause: str | None


def evaluate_limits(book: LimitsBook | None, application_crore: Decimal | None,
                    board: str) -> list[LimitResult]:
    if book is None:
        return []
    out = []
    for line in book.lines:
        base = getattr(book, f"{line.basis}_crore")
        limit = base * line.pct / m.HUNDRED if base is not None else None
        current = line.current_exposure_crore
        available = limit - current if limit is not None and current is not None else None
        after = available - application_crore if available is not None and application_crore is not None else None
        common = dict(id=line.id, name=line.name, kind=line.kind, basis=BASIS_LABEL[line.basis], pct=line.pct,
                      base_crore=base, limit_crore=limit, current_exposure_crore=line.current_exposure_crore,
                      available_crore=available, application_crore=application_crore,
                      after_application_crore=after, clause=line.clause)
        if line.applies_to != "all" and line.applies_to != board:
            out.append(LimitResult(**common, status="not_applicable",
                                   reason=f"applies to {line.applies_to} IPOs; this is a {board} IPO"))
        elif base is None:
            out.append(LimitResult(**common, status="manual_review",
                                   reason=f"{BASIS_LABEL[line.basis]} not in the limits book"))
        elif line.current_exposure_crore is None:
            out.append(LimitResult(**common, status="manual_review", reason="current exposure not stated"))
        elif application_crore is None:
            out.append(LimitResult(**common, status="manual_review", reason="no application amount entered"))
        elif after is not None and after >= 0:
            out.append(LimitResult(**common, status="pass",
                                   reason="room left = limit - current exposure - application"))
        else:
            out.append(LimitResult(**common, status="fail",
                                   reason="the application is larger than the room left under this limit"))
    return out
