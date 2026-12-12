"""Deterministic calculation engine.

Every metric is computed with Decimal on unrounded inputs and returned as a
CalculatedMetric record that carries its formula, inputs and lineage. Invalid maths
(division by zero, negative denominators, mixed periods) is reported as an exception on
the record instead of producing a number.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, localcontext
from uuid import UUID

from capcheck.domain.records import CalculatedMetric

CRORE = Decimal(10) ** 7
HUNDRED = Decimal(100)


@dataclass(frozen=True)
class Input:
    """A verified input value with the record it came from."""

    value: Decimal
    record_id: UUID | None = None
    period: str | None = None


class _MathError(Exception):
    pass


def _div(numerator: Decimal, denominator: Decimal, *, allow_negative_denominator: bool = False) -> Decimal:
    if denominator == 0:
        raise _MathError("division by zero")
    if denominator < 0 and not allow_negative_denominator:
        raise _MathError("negative denominator")
    with localcontext() as ctx:
        ctx.prec = 34  # far beyond any rounding shown in the outputs
        return numerator / denominator


def calculate(
    *,
    ipo_id: UUID,
    metric: str,
    formula: str,
    unit: str,
    inputs: Mapping[str, Input],
    fn: Callable[[Mapping[str, Decimal]], Decimal],
    require_same_period: bool = False,
) -> CalculatedMetric:
    """Run one calculation and wrap the result, or the reason it failed, in a record."""
    values = {name: item.value for name, item in inputs.items()}
    periods = {item.period for item in inputs.values() if item.period}
    period = periods.pop() if len(periods) == 1 else None

    exception: str | None = None
    result: Decimal | None = None
    if require_same_period and len({i.period for i in inputs.values()}) > 1:
        exception = "non-comparable periods: " + ", ".join(sorted(str(i.period) for i in inputs.values()))
    else:
        try:
            result = fn(values)
        except _MathError as exc:
            exception = str(exc)

    return CalculatedMetric(
        ipo_id=ipo_id,
        metric=metric,
        result=result,
        formula=formula,
        inputs=values,
        input_record_ids=tuple(i.record_id for i in inputs.values() if i.record_id),
        period=period,
        unit=unit,
        exception=exception,
    )


# --- Metric library -------------------------------------------------------------------
# Each function takes named inputs and returns a CalculatedMetric.


def issue_size_crore(ipo_id: UUID, offered_shares: Input, price: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="issue_size", unit="INR crore",
        formula="offered_shares * price / 1e7",
        inputs={"offered_shares": offered_shares, "price": price},
        fn=lambda v: v["offered_shares"] * v["price"] / CRORE,
    )


def market_cap_crore(ipo_id: UUID, post_issue_shares: Input, price: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="market_cap", unit="INR crore",
        formula="post_issue_shares * price / 1e7",
        inputs={"post_issue_shares": post_issue_shares, "price": price},
        fn=lambda v: v["post_issue_shares"] * v["price"] / CRORE,
    )


def post_issue_shares(ipo_id: UUID, pre_issue_shares: Input, fresh_issue_shares: Input) -> CalculatedMetric:
    """For a pure offer for sale, fresh_issue_shares is 0 and the count does not change."""
    return calculate(
        ipo_id=ipo_id, metric="post_issue_shares", unit="count",
        formula="pre_issue_shares + fresh_issue_shares",
        inputs={"pre_issue_shares": pre_issue_shares, "fresh_issue_shares": fresh_issue_shares},
        fn=lambda v: v["pre_issue_shares"] + v["fresh_issue_shares"],
    )


def ratio_pct(ipo_id: UUID, metric: str, numerator: Input, denominator: Input, formula: str) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric=metric, unit="percent", formula=formula,
        inputs={"numerator": numerator, "denominator": denominator}, require_same_period=True,
        fn=lambda v: _div(v["numerator"], v["denominator"]) * HUNDRED,
    )


def pat_margin(ipo_id: UUID, pat: Input, revenue: Input) -> CalculatedMetric:
    return ratio_pct(ipo_id, "pat_margin", pat, revenue, "pat / revenue_from_operations * 100")


def ebitda_margin(ipo_id: UUID, ebitda: Input, revenue: Input) -> CalculatedMetric:
    return ratio_pct(ipo_id, "ebitda_margin", ebitda, revenue, "ebitda / revenue_from_operations * 100")


def return_on_net_worth(ipo_id: UUID, pat: Input, net_worth: Input) -> CalculatedMetric:
    return ratio_pct(ipo_id, "ronw", pat, net_worth, "pat / net_worth * 100")


def growth_pct(ipo_id: UUID, metric: str, current: Input, previous: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric=metric, unit="percent",
        formula="(current - previous) / previous * 100",
        inputs={"current": current, "previous": previous},
        fn=lambda v: _div(v["current"] - v["previous"], v["previous"]) * HUNDRED,
    )


def debt_to_equity(ipo_id: UUID, total_borrowing: Input, net_worth: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="debt_to_equity", unit="x",
        formula="total_borrowing / net_worth",
        inputs={"total_borrowing": total_borrowing, "net_worth": net_worth}, require_same_period=True,
        fn=lambda v: _div(v["total_borrowing"], v["net_worth"]),
    )


def debt_to_equity_split(ipo_id: UUID, long_term: Input, short_term: Input, net_worth: Input) -> CalculatedMetric:
    """Debt to equity where the balance sheet prints long- and short-term borrowings separately."""
    return calculate(
        ipo_id=ipo_id, metric="debt_to_equity", unit="x",
        formula="(long_term_borrowings + short_term_borrowings) / net_worth",
        inputs={"long_term_borrowings": long_term, "short_term_borrowings": short_term, "net_worth": net_worth},
        require_same_period=True,
        fn=lambda v: _div(v["long_term_borrowings"] + v["short_term_borrowings"], v["net_worth"]),
    )


def offer_size_crore(ipo_id: UUID, offered_shares: Input, price: Input, employee_shares: Input,
                     employee_discount: Input) -> CalculatedMetric:
    """Offer size net of the discount given on the employee reservation portion."""
    return calculate(
        ipo_id=ipo_id, metric="offer_size", unit="INR crore",
        formula="(offered_shares * price - employee_shares * employee_discount) / 1e7",
        inputs={"offered_shares": offered_shares, "price": price, "employee_shares": employee_shares,
                "employee_discount": employee_discount},
        fn=lambda v: (v["offered_shares"] * v["price"] - v["employee_shares"] * v["employee_discount"]) / CRORE,
    )


def share_pct(ipo_id: UUID, metric: str, part: Input, whole: Input, formula: str) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric=metric, unit="percent", formula=formula,
        inputs={"part": part, "whole": whole}, fn=lambda v: _div(v["part"], v["whole"]) * HUNDRED,
    )


def price_to_earnings(ipo_id: UUID, price: Input, eps: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="pe", unit="x", formula="price / diluted_eps",
        inputs={"price": price, "diluted_eps": eps},
        fn=lambda v: _div(v["price"], v["diluted_eps"]),
    )


def price_to_book(ipo_id: UUID, price: Input, nav_per_share: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="pb", unit="x", formula="price / nav_per_share",
        inputs={"price": price, "nav_per_share": nav_per_share},
        fn=lambda v: _div(v["price"], v["nav_per_share"]),
    )


def cash_conversion(ipo_id: UUID, cfo: Input, pat: Input) -> CalculatedMetric:
    """CFO / PAT. Negative CFO with positive PAT is a working-capital red flag."""
    return calculate(
        ipo_id=ipo_id, metric="cash_conversion", unit="x", formula="cfo / pat",
        inputs={"cfo": cfo, "pat": pat}, require_same_period=True,
        fn=lambda v: _div(v["cfo"], v["pat"]),
    )


def ofs_share_pct(ipo_id: UUID, ofs_amount: Input, issue_size: Input) -> CalculatedMetric:
    return calculate(
        ipo_id=ipo_id, metric="ofs_share", unit="percent", formula="ofs_amount / issue_size * 100",
        inputs={"ofs_amount": ofs_amount, "issue_size": issue_size},
        fn=lambda v: _div(v["ofs_amount"], v["issue_size"]) * HUNDRED,
    )


def holding_limit_amount_crore(
    ipo_id: UUID, post_issue_shares: Input, limit_pct: Input, price: Input
) -> CalculatedMetric:
    """Rupee value of the largest holding that stays at the limit (e.g. 1% of the company)."""
    return calculate(
        ipo_id=ipo_id, metric="holding_limit_amount", unit="INR crore",
        formula="post_issue_shares * limit_pct / 100 * price / 1e7",
        inputs={"post_issue_shares": post_issue_shares, "limit_pct": limit_pct, "price": price},
        fn=lambda v: v["post_issue_shares"] * v["limit_pct"] / HUNDRED * v["price"] / CRORE,
    )


# --- Identity checks ------------------------------------------------------------------


@dataclass(frozen=True)
class IdentityCheck:
    name: str
    computed: Decimal
    stated: Decimal
    places: int
    ok: bool
    difference: Decimal


def check_identity(name: str, computed: Decimal, stated: Decimal, places: int = 2) -> IdentityCheck:
    """Compare a recomputed value with the value the document states, at the document's
    own precision. A mismatch is an exception for review, never silently fixed."""
    q = Decimal(1).scaleb(-places)
    diff = (computed - stated).quantize(q)
    return IdentityCheck(name, computed, stated, places, computed.quantize(q) == stated.quantize(q), diff)
