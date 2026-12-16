"""IPO working: verified fields in, calculated metrics and policy facts out.

Only values a person can rely on are used: GREEN fields, or fields a person has confirmed
or corrected (created_by is not "system"). Anything else becomes a gap, and the metrics
that need it carry an exception instead of a number. Every metric keeps the ids of the
field records it was calculated from.

Where a document also prints a figure that code can recompute (market capitalisation,
offer size, P/E, price as a multiple of face value), both are shown side by side at the
document's own precision. A mismatch is an exception for review, never silently fixed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from capcheck.domain.numbers import Unit, convert, to_crore
from capcheck.domain.records import Basis, CalculatedMetric, Confidence, ExtractedField, ValidationStatus
from capcheck.engine import metrics as m
from capcheck.engine.metrics import Input
from capcheck.policy.engine import PolicyFacts

MONEY_UNITS = {Unit.RUPEE, Unit.THOUSAND, Unit.LAKH, Unit.MILLION, Unit.CRORE, Unit.BILLION}
PRICE_POINTS = {"cap": "price_band_upper", "floor": "price_band_lower"}


@dataclass(frozen=True)
class StatedCheck:
    """A figure the document prints, recomputed by code from other verified fields."""

    name: str
    computed: Decimal | None
    stated: Decimal | None
    unit: str
    ok: bool | None  # None: one side missing, so nothing to compare
    stated_field_id: UUID | None
    note: str


@dataclass(frozen=True)
class Working:
    ipo_id: UUID
    price_point: str
    price: Decimal | None
    annual_periods: list[str]
    metrics: list[CalculatedMetric]
    checks: list[StatedCheck]
    facts: PolicyFacts
    gaps: list[str] = field(default_factory=list)
    # Verified inputs later steps reuse (allotment scenarios): price, lot, face value, shares.
    inputs: dict[str, Input | None] = field(default_factory=dict)


def usable(f: ExtractedField) -> bool:
    return f.value is not None and (f.confidence is Confidence.GREEN or f.created_by != "system")


_MONTH_NO = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"), start=1)}


def _fy_order(period: str) -> int:
    """FY99 is 1999 and FY26 is 2026: two-digit years from 70 belong to the 1900s."""
    try:
        yy = int(period[2:])
    except ValueError:
        return 0
    return yy + (1900 if yy >= 70 else 2000)


def _stub_order(period: str) -> tuple[int, int]:
    """'Sep-2025' before 'Jun-2026': by date, not alphabetically."""
    month, _, year = period.partition("-")
    try:
        return int(year), _MONTH_NO.get(month[:3].lower(), 0)
    except ValueError:
        return 0, 0


@dataclass(frozen=True)
class OfferShares:
    """The shares offered (fresh issue plus offer for sale) and the employee reservation, with
    the calculations and gaps behind them. Shared by the working and the anchor book so both
    use the same offer."""
    offered: Input | None
    employee: Input | None
    discount: Input | None
    metrics: list[CalculatedMetric]
    gaps: list[str]


def offer_shares(ipo_id: UUID, fields: Iterable[ExtractedField]) -> OfferShares:
    fs = _Fields(fields)
    out: list[CalculatedMetric] = []
    ofs = fs.input("offer_for_sale_shares")
    # Fresh issue: as the documents state it; otherwise post-offer less pre-offer shares (a pure
    # offer for sale gives 0). Never assumed.
    if ("fresh_issue_shares", None) in fs.by_key:
        fresh = fs.input("fresh_issue_shares")
    else:
        post, pre = fs.input("post_offer_shares"), fs.input("issued_capital_shares")
        fresh = None
        if _need(post, pre):
            derived = m.calculate(ipo_id=ipo_id, metric="fresh_issue_shares", unit="shares",
                                  formula="post_offer_shares - pre_offer_shares (fresh issue not stated)",
                                  inputs={"post_offer_shares": post, "pre_offer_shares": pre},
                                  fn=lambda v: v["post_offer_shares"] - v["pre_offer_shares"])
            if derived.result is not None and derived.result < 0:
                derived = derived.model_copy(update={"result": None,
                                                     "exception": "post-offer shares below pre-offer shares"})
            out.append(derived)
            fresh = Input(derived.result, None) if derived.result is not None else None
        else:
            fs.gaps.append("fresh issue shares: not stated, and pre- and post-offer shares not both verified")
    if _need(ofs, fresh):
        offered = m.calculate(ipo_id=ipo_id, metric="offered_shares", unit="shares",
                              formula="fresh_issue_shares + offer_for_sale_shares",
                              inputs={"fresh_issue_shares": fresh, "offer_for_sale_shares": ofs},
                              fn=lambda v: v["fresh_issue_shares"] + v["offer_for_sale_shares"])
        out.append(offered)
        offered_in = Input(offered.result, None) if offered.result is not None else None
    else:
        out.append(_missing(ipo_id, "offered_shares", "fresh_issue_shares + offer_for_sale_shares", "shares", None,
                            "fresh issue and offer for sale shares"))
        offered_in = None
    # Employee reservation: an RHP without one says nothing, so absent means none. It is flagged
    # for a person to confirm; a reservation printed as [●] or awaiting review stays blank.
    zero = Input(Decimal(0), None)
    if ("employee_reservation_shares", None) not in fs.by_key:
        fs.gaps.append("employee reservation: none found in the documents, taken as 0 (confirm)")
        employee, discount = zero, zero
    else:
        employee = fs.input("employee_reservation_shares")
        if ("employee_discount", None) not in fs.by_key:
            fs.gaps.append("employee discount: none found in the documents, taken as 0 (confirm)")
            discount = zero
        else:
            discount = fs.input("employee_discount")
    return OfferShares(offered_in, employee, discount, out, fs.gaps)


class _Fields:
    def __init__(self, fields: Iterable[ExtractedField]):
        self.by_key = {(f.field, f.period): f for f in fields}
        self.gaps: list[str] = []

    def get(self, name: str, period: str | None = None) -> ExtractedField | None:
        f = self.by_key.get((name, period))
        if f is None:
            self.gaps.append(f"{name}{' ' + period if period else ''}: not extracted")
            return None
        if not usable(f):
            if f.status is ValidationStatus.MISSING:
                state = "printed as [●]"
            elif f.value is None:
                state = f"RED: {f.checks_failed[0] if f.checks_failed else 'not verified'}"
            else:
                state = f"{f.confidence.value}, awaiting review"
            self.gaps.append(f"{name}{' ' + period if period else ''}: {state}")
            return None
        return f

    def input(self, name: str, period: str | None = None, *, crore: bool = False) -> Input | None:
        f = self.get(name, period)
        if f is None:
            return None
        value = Decimal(f.value)
        if crore:
            if f.unit not in {u.value for u in Unit} or Unit(f.unit) not in MONEY_UNITS:
                self.gaps.append(f"{name}{' ' + period if period else ''}: no money unit stated")
                return None
            value = to_crore(value, Unit(f.unit))
        return Input(value, f.id, period)

    def periods(self) -> tuple[list[str], list[str]]:
        found = {p for (_, p) in self.by_key if p}
        annual = sorted((p for p in found if p.startswith("FY")), key=_fy_order)
        stubs = sorted((p for p in found if not p.startswith("FY")), key=_stub_order)
        return annual, stubs

    def basis(self, period: str) -> Basis | None:
        bases = {f.basis for (name, p), f in self.by_key.items() if p == period and f.basis is not Basis.NOT_APPLICABLE}
        return bases.pop() if len(bases) == 1 else None


def _missing(ipo_id: UUID, metric: str, formula: str, unit: str, period: str | None, what: str) -> CalculatedMetric:
    return CalculatedMetric(ipo_id=ipo_id, metric=metric, result=None, formula=formula, inputs={},
                            period=period, unit=unit, exception=f"input not verified: {what}")


def _need(*inputs: Input | None) -> bool:
    return all(i is not None for i in inputs)


def _stated(name: str, computed: Decimal | None, computed_unit: Unit | None, stated: ExtractedField | None,
            note: str) -> StatedCheck:
    """Compare at the stated figure's own precision and in its own unit."""
    if computed is None or stated is None or stated.value is None:
        return StatedCheck(name, computed, Decimal(stated.value) if stated and stated.value is not None else None,
                           stated.unit if stated and stated.unit else (computed_unit.value if computed_unit else ""),
                           None, stated.id if stated else None,
                           "nothing to compare: one side is not available")
    stated_value = Decimal(stated.value)
    unit = Unit(stated.unit) if stated.unit else None
    if computed_unit is not None and unit is not None and computed_unit is not unit:
        computed = convert(computed, computed_unit, unit)
    places = max(0, -stated_value.as_tuple().exponent)
    q = Decimal(1).scaleb(-places)
    ok = computed.quantize(q) == stated_value.quantize(q)
    return StatedCheck(name, computed, stated_value, stated.unit or "", ok, stated.id,
                       note if ok else f"{note}; mismatch of {(computed - stated_value).quantize(q)}")


def build_working(ipo_id: UUID, fields: Iterable[ExtractedField], price_point: str = "cap") -> Working:
    if price_point not in PRICE_POINTS:
        raise ValueError(f"price_point must be one of {sorted(PRICE_POINTS)}")
    fs = _Fields(fields)
    annual, stubs = fs.periods()
    out: list[CalculatedMetric] = []

    price = fs.input(PRICE_POINTS[price_point])
    post_shares = fs.input("post_offer_shares")
    offer = offer_shares(ipo_id, fs.by_key.values())
    ofs_shares, emp_shares, discount = offer.offered, offer.employee, offer.discount
    fs.gaps.extend(g for g in offer.gaps if g not in fs.gaps)
    face_value = fs.input("face_value")

    # --- Offer metrics ----------------------------------------------------------------
    mcap = (m.market_cap_crore(ipo_id, post_shares, price) if _need(post_shares, price) else
            _missing(ipo_id, "market_cap", "post_issue_shares * price / 1e7", "INR crore", None,
                     "post-offer shares and price"))
    out.append(mcap)
    out += offer.metrics

    offer_formula = "(offered_shares * price - employee_shares * employee_discount) / 1e7"
    out.append(m.offer_size_crore(ipo_id, ofs_shares, price, emp_shares, discount)
               if _need(ofs_shares, price, emp_shares, discount) else
               _missing(ipo_id, "offer_size", offer_formula, "INR crore", None,
                        "shares offered, price, employee reservation and discount"))
    if _need(ofs_shares, post_shares):
        out.append(m.share_pct(ipo_id, "offer_pct_of_post_offer_shares", ofs_shares, post_shares,
                               "offered_shares / post_issue_shares * 100"))

    # --- Offer structure and full book (SEBI ICDR Reg. 6(1) book building) ---------------
    out += _structure(ipo_id, fs, ofs_shares, emp_shares, price)

    latest_fy = annual[-1] if annual else None
    eps = fs.input("eps_diluted", latest_fy) if latest_fy else None
    pe = (m.price_to_earnings(ipo_id, price, eps) if _need(price, eps) else
          _missing(ipo_id, "pe", "price / diluted_eps", "x", latest_fy, f"price and diluted EPS {latest_fy}"))
    out.append(pe.model_copy(update={"period": latest_fy}))

    # --- Financial metrics per full year ----------------------------------------------
    pat_crore: dict[str, Decimal] = {}
    for fy in annual:
        revenue = fs.input("revenue_from_operations", fy, crore=True)
        pat = fs.input("pat", fy, crore=True)
        ebitda = fs.input("ebitda_reported", fy, crore=True)
        equity = fs.input("total_equity", fy, crore=True)
        lt, st = fs.input("long_term_borrowings", fy, crore=True), fs.input("short_term_borrowings", fy, crore=True)
        if pat is not None:
            pat_crore[fy] = pat.value
        if _need(pat, revenue):
            out.append(m.pat_margin(ipo_id, pat, revenue))
        if _need(ebitda, revenue):
            out.append(m.ebitda_margin(ipo_id, ebitda, revenue))
        if _need(pat, equity):
            out.append(m.return_on_net_worth(ipo_id, pat, equity))
        if _need(lt, st, equity):
            out.append(m.debt_to_equity_split(ipo_id, lt, st, equity))

    # --- Growth: only between periods on the same basis -------------------------------
    for prev, cur in zip(annual, annual[1:], strict=False):
        for name, metric in (("revenue_from_operations", "revenue_growth"), ("pat", "pat_growth")):
            a, b = fs.input(name, cur, crore=True), fs.input(name, prev, crore=True)
            if not _need(a, b):
                continue
            calc = m.growth_pct(ipo_id, metric, a, b).model_copy(update={"period": f"{prev}-{cur}"})
            basis_a, basis_b = fs.basis(cur), fs.basis(prev)
            if basis_a and basis_b and basis_a is not basis_b:
                calc = calc.model_copy(update={
                    "result": None,
                    "exception": f"non-comparable basis: {prev} {basis_b.value} vs {cur} {basis_a.value}"})
            out.append(calc)

    # --- Figures the documents print, recomputed --------------------------------------
    by = fs.by_key.get
    checks = [
        _stated("market cap at cap price", _at(post_shares, fs.input("price_band_upper")), Unit.RUPEE,
                by(("market_cap_at_cap_million", None)), "post-offer shares x cap price"),
        _stated("market cap at floor price", _at(post_shares, fs.input("price_band_lower")), Unit.RUPEE,
                by(("market_cap_at_floor_million", None)), "post-offer shares x floor price"),
        _stated("offer size at cap price", _offer(ofs_shares, fs.input("price_band_upper"), emp_shares, discount),
                Unit.RUPEE, by(("offer_size_at_cap_million", None)),
                "offer shares x cap price, less the employee discount"),
        _stated("P/E at cap price", _ratio(fs.input("price_band_upper"), eps), None,
                by(("pe_diluted_at_cap", None)), f"cap price / diluted EPS {latest_fy}"),
        _stated("cap price as multiple of face value", _ratio(fs.input("price_band_upper"), face_value), None,
                by(("cap_price_times_face_value", None)), "cap price / face value"),
    ]

    facts = PolicyFacts(
        market_cap_crore=mcap.result,
        annual_pat_crore={fy: pat_crore[fy] for fy in annual if fy in pat_crore},
        stub_pat_crore={p: i.value for p in stubs if (i := fs.input("pat", p, crore=True)) is not None},
        post_issue_shares=post_shares.value if post_shares else None,
        price=price.value if price else None,
    )
    gaps = sorted(set(fs.gaps))
    inputs = {"price": price, "post_offer_shares": post_shares, "face_value": face_value,
              "min_bid_lot": fs.input("min_bid_lot")}
    return Working(ipo_id, price_point, facts.price, annual, out, checks, facts, gaps, inputs)


def _structure(ipo_id: UUID, fs: _Fields, offered: Input | None, employee: Input | None,
               price: Input | None) -> list[CalculatedMetric]:
    """Net offer, QIB portion, anchor portion and the full book.

    The full book is the offer less the anchor portion and the employee reservation: the
    largest application the book can take outside the anchor round. The anchor portion is the
    most the RHP allows (its percentage of the QIB portion); the actual anchor allocation, when
    filed, can only be smaller, so the full book here is never understated.
    """
    qib_pct, anchor_pct = fs.input("qib_portion_pct"), fs.input("anchor_portion_pct_of_qib")
    if not _need(offered, employee):
        return [_missing(ipo_id, "full_book", "(offered - employee) * (1 - qib% * anchor%) * price / 1e7",
                         "INR crore", None, "offer shares and employee reservation")]
    net = m.calculate(ipo_id=ipo_id, metric="net_offer_shares", unit="shares",
                      formula="offered_shares - employee_reservation_shares",
                      inputs={"offered_shares": offered, "employee_reservation_shares": employee},
                      fn=lambda v: v["offered_shares"] - v["employee_reservation_shares"])
    out = [net]
    if not _need(qib_pct, anchor_pct):
        out.append(_missing(ipo_id, "full_book", "net_offer_shares * (1 - qib% * anchor%) * price / 1e7",
                            "INR crore", None, "QIB and anchor portions (% of the net offer)"))
        return out
    net_in = Input(net.result, None)
    qib = m.calculate(ipo_id=ipo_id, metric="qib_portion_shares", unit="shares",
                      formula="net_offer_shares * qib_portion_pct / 100",
                      inputs={"net_offer_shares": net_in, "qib_portion_pct": qib_pct},
                      fn=lambda v: v["net_offer_shares"] * v["qib_portion_pct"] / m.HUNDRED)
    anchor = m.calculate(ipo_id=ipo_id, metric="anchor_portion_shares", unit="shares",
                         formula="qib_portion_shares * anchor_portion_pct_of_qib / 100 (the most the RHP allows)",
                         inputs={"qib_portion_shares": Input(qib.result, None),
                                 "anchor_portion_pct_of_qib": anchor_pct},
                         fn=lambda v: v["qib_portion_shares"] * v["anchor_portion_pct_of_qib"] / m.HUNDRED)
    full = m.calculate(ipo_id=ipo_id, metric="full_book_shares", unit="shares",
                       formula="net_offer_shares - anchor_portion_shares",
                       inputs={"net_offer_shares": net_in, "anchor_portion_shares": Input(anchor.result, None)},
                       fn=lambda v: v["net_offer_shares"] - v["anchor_portion_shares"])
    out += [qib, anchor, full]
    if price is None:
        out.append(_missing(ipo_id, "full_book", "full_book_shares * price / 1e7", "INR crore", None, "price"))
        return out
    out.append(m.calculate(ipo_id=ipo_id, metric="full_book", unit="INR crore",
                           formula="full_book_shares * price / 1e7",
                           inputs={"full_book_shares": Input(full.result, None), "price": price},
                           fn=lambda v: v["full_book_shares"] * v["price"] / m.CRORE))
    return out


def _at(shares: Input | None, price: Input | None) -> Decimal | None:
    return shares.value * price.value if shares and price else None


def _offer(shares: Input | None, price: Input | None, emp: Input | None, discount: Input | None) -> Decimal | None:
    if not (shares and price and emp and discount):
        return None
    return shares.value * price.value - emp.value * discount.value


def _ratio(a: Input | None, b: Input | None) -> Decimal | None:
    if not (a and b) or b.value <= 0:
        return None
    return a.value / b.value
