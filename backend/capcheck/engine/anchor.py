"""Anchor book: what the allocation letter says, recomputed and checked.

Inputs are the per-investor rows and summary figures read from the anchor allocation letter,
the issue split the NSE publishes after the anchor round, and the RHP's offer structure.
Only values a person can rely on are used (GREEN, or confirmed by a person); anything else
is a gap. Every metric keeps the ids of the field records it was calculated from, and every
figure the letter itself prints (its totals, its category split) is recomputed and compared,
never copied.

Investor categories come from the letter's own sub-tables (see capcheck.extract.anchor):
nothing is inferred from a name, so an investor the letter does not list in a sub-table is
"unclassified" and shown as such.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from pydantic import BaseModel

from capcheck.domain.records import CalculatedMetric, ExtractedField
from capcheck.engine import metrics as m
from capcheck.engine.metrics import Input
from capcheck.engine.working import offer_shares, usable
from capcheck.extract.anchor import CATEGORY_RULES, ROW_FIELD

CRORE = Decimal(10_000_000)
CATEGORIES = ("domestic_mutual_fund", "life_insurer", "unclassified")
CATEGORY_NAMES = {"domestic_mutual_fund": "Domestic mutual fund schemes", "life_insurer": "Life insurers",
                  "unclassified": "Not categorised in the letter"}


class AnchorFact(BaseModel):
    """A value read from a document, with the record it came from."""

    value: Decimal | str
    unit: str | None
    field_id: UUID
    confidence: str


class AnchorInvestor(BaseModel):
    serial: int
    name: AnchorFact | None
    category: AnchorFact | None
    shares: AnchorFact | None
    price: AnchorFact | None
    amount: AnchorFact | None
    pct_stated: AnchorFact | None
    share_pct: CalculatedMetric | None  # shares / anchor book x 100, recomputed
    usable: bool  # shares verified: counted in the sums


class AnchorCheck(BaseModel):
    """A figure a document prints, or a bound the RHP sets, against what code recomputes."""

    name: str
    computed: Decimal | None
    stated: Decimal | None
    unit: str
    relation: str  # "=", "<=", ">="
    ok: bool | None
    stated_field_id: UUID | None
    note: str


class AnchorAnalysis(BaseModel):
    ipo_id: UUID
    available: bool  # an anchor allocation letter has been read
    allocation_date: AnchorFact | None
    bidding_date: AnchorFact | None
    offer_open_date: AnchorFact | None
    offer_close_date: AnchorFact | None
    price: AnchorFact | None
    stated_shares: AnchorFact | None
    stated_amount: AnchorFact | None
    metrics: list[CalculatedMetric]
    investors: list[AnchorInvestor]
    checks: list[AnchorCheck]
    category_split: list[AnchorCategory]
    classification_rules: dict[str, str]
    gaps: list[str]


class AnchorCategory(BaseModel):
    category: str
    name: str
    investors: int
    shares: CalculatedMetric | None
    pct: CalculatedMetric | None
    stated_shares: AnchorFact | None
    stated_pct: AnchorFact | None
    stated_schemes: AnchorFact | None


def _fact(f: ExtractedField | None) -> AnchorFact | None:
    if f is None or f.value is None:
        return None
    return AnchorFact(value=f.value, unit=f.unit, field_id=f.id, confidence=f.confidence.value)


def _input(f: ExtractedField | None) -> Input | None:
    if f is None or not usable(f) or not isinstance(f.value, Decimal):
        return None
    return Input(f.value, f.id)


def _metric(ipo_id: UUID, name: str, formula: str, unit: str, inputs: dict[str, Input], fn,
            period: str | None = None) -> CalculatedMetric:
    out = m.calculate(ipo_id=ipo_id, metric=name, formula=formula, unit=unit, inputs=inputs, fn=fn)
    return out.model_copy(update={"period": period}) if period else out


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def analyse_anchor(ipo_id: UUID, fields: Iterable[ExtractedField]) -> AnchorAnalysis:
    by_key = {(f.field, f.period): f for f in fields}

    def get(name: str) -> ExtractedField | None:
        return by_key.get((name, None))

    def fact(name: str) -> AnchorFact | None:
        return _fact(get(name))

    rows: dict[int, dict[str, ExtractedField]] = {}
    for (name, period), f in by_key.items():
        mt = ROW_FIELD.match(name)
        if mt and period is None:
            rows.setdefault(int(mt.group("serial")), {})[mt.group("cell")] = f

    gaps: list[str] = []
    metrics: list[CalculatedMetric] = []
    checks: list[AnchorCheck] = []
    investors: list[AnchorInvestor] = []
    if not rows:
        gaps.append("anchor allocation letter not read: no anchor investor rows")
    price_in = _input(get("anchor_allocation_price"))
    if get("anchor_allocation_price") is not None and price_in is None:
        gaps.append("anchor allocation price not verified")

    # --- the book: sum of the rows ----------------------------------------------------------
    share_inputs: dict[str, Input] = {}
    for serial in sorted(rows):
        s = _input(rows[serial].get("shares"))
        if s is None:
            gaps.append(f"anchor investor {serial}: shares not verified, left out of the sums")
        else:
            share_inputs[f"row_{serial}_shares"] = s
    book = None
    if share_inputs:
        book = _metric(ipo_id, "anchor_book_shares", "sum of the shares allocated to each anchor investor", "shares",
                       share_inputs, lambda v: sum(v.values(), Decimal(0)))
        metrics.append(book)
    stated_shares = get("anchor_shares_allocated")
    if book is not None and book.result is not None:
        _compare(checks, "anchor book (shares): rows vs the letter's total", book.result, stated_shares, "shares",
                 "sum of the rows against the TOTAL the letter prints")
    book_in = Input(book.result, None) if book is not None and book.result is not None else None
    if book_in is not None and price_in is not None:
        crore = _metric(ipo_id, "anchor_book_crore", "anchor_book_shares x allocation price / 1,00,00,000",
                        "INR crore", {"anchor_book_shares": book_in, "anchor_allocation_price": price_in},
                        lambda v: v["anchor_book_shares"] * v["anchor_allocation_price"] / CRORE)
        metrics.append(crore)
        stated_amount = get("anchor_total_amount")
        if crore.result is not None and stated_amount is not None and isinstance(stated_amount.value, Decimal):
            _compare(checks, "anchor book (INR): shares x price vs the letter's total amount",
                     crore.result * CRORE, stated_amount, "INR", "rows x price against the TOTAL amount printed")

    # --- each investor's share, concentration -----------------------------------------------
    by_size: list[tuple[Decimal, int]] = []
    for serial in sorted(rows):
        r = rows[serial]
        s = _input(r.get("shares"))
        share_pct = None
        if s is not None and book_in is not None and book_in.value:
            share_pct = _metric(ipo_id, "anchor_share_pct", "shares / anchor_book_shares x 100", "percent",
                                {"shares": s, "anchor_book_shares": book_in},
                                lambda v: v["shares"] / v["anchor_book_shares"] * m.HUNDRED, period=f"row {serial}")
            metrics.append(share_pct)
            stated_pct = r.get("pct")
            if stated_pct is not None and isinstance(stated_pct.value, Decimal) and share_pct.result is not None:
                if abs(_q2(share_pct.result) - stated_pct.value) > Decimal("0.01"):
                    checks.append(AnchorCheck(
                        name=f"anchor investor {serial}: share of the book", computed=_q2(share_pct.result),
                        stated=stated_pct.value, unit="percent", relation="=", ok=False,
                        stated_field_id=stated_pct.id, note="recomputed share differs from the printed percentage"))
            by_size.append((s.value, serial))
        investors.append(AnchorInvestor(
            serial=serial, name=_fact(r.get("name")), category=_fact(r.get("category")), shares=_fact(r.get("shares")),
            price=_fact(r.get("price")), amount=_fact(r.get("amount")), pct_stated=_fact(r.get("pct")),
            share_pct=share_pct, usable=s is not None))
    by_size.sort(key=lambda t: (-t[0], t[1]))
    if book_in is not None:
        metrics.append(_metric(ipo_id, "anchor_investor_count", "number of rows in the allocation table", "investors",
                               {f"row_{serial}": Input(Decimal(1), rows[serial]["shares"].id)
                                for serial in sorted(rows) if "shares" in rows[serial]},
                               lambda v: Decimal(len(v))))
        for n in (5, 10):
            top = by_size[:n]
            if len(by_size) < n:
                continue
            top_inputs = {f"row_{serial}_shares": share_inputs[f"row_{serial}_shares"] for _, serial in top}
            shares_n = _metric(ipo_id, f"anchor_top{n}_shares", f"sum of the {n} largest allocations", "shares",
                               top_inputs, lambda v: sum(v.values(), Decimal(0)))
            metrics.append(shares_n)
            if shares_n.result is not None:
                metrics.append(_metric(ipo_id, f"anchor_top{n}_pct", f"anchor_top{n}_shares / anchor_book_shares x 100",
                                       "percent", {f"anchor_top{n}_shares": Input(shares_n.result, None),
                                                   "anchor_book_shares": book_in},
                                       lambda v, n=n: v[f"anchor_top{n}_shares"] / v["anchor_book_shares"] * m.HUNDRED))

    # --- category split, from the letter's own sub-tables -----------------------------------
    split: list[AnchorCategory] = []
    prefix = {"domestic_mutual_fund": "anchor_mf", "life_insurer": "anchor_insurer"}
    for category in CATEGORIES:
        members = [serial for serial in sorted(rows)
                   if (c := rows[serial].get("category")) is not None and c.value == category
                   and (category == "unclassified" or usable(c))]
        inputs = {f"row_{serial}_shares": share_inputs[f"row_{serial}_shares"] for serial in members
                  if f"row_{serial}_shares" in share_inputs}
        shares_m = pct_m = None
        if book_in is not None:
            shares_m = _metric(ipo_id, f"anchor_{category}_shares",
                               f"sum of the shares allocated to investors the letter lists as {category}", "shares",
                               inputs, lambda v: sum(v.values(), Decimal(0)))
            pct_m = _metric(ipo_id, f"anchor_{category}_pct", f"anchor_{category}_shares / anchor_book_shares x 100",
                            "percent", {f"anchor_{category}_shares": Input(shares_m.result or Decimal(0), None),
                                        "anchor_book_shares": book_in},
                            lambda v, c=category: v[f"anchor_{c}_shares"] / v["anchor_book_shares"] * m.HUNDRED)
            metrics += [shares_m, pct_m]
        p = prefix.get(category)
        stated_s = get(f"{p}_shares") if p else None
        stated_p = get(f"{p}_pct") if p else None
        stated_n = get(f"{p}_schemes") if p else None
        if shares_m is not None and shares_m.result is not None and stated_s is not None:
            _compare(checks, f"{CATEGORY_NAMES[category]}: shares in the sub-table rows vs the letter's figure",
                     shares_m.result, stated_s, "shares", "rows the letter lists under this category")
        if pct_m is not None and pct_m.result is not None and stated_p is not None:
            _compare(checks, f"{CATEGORY_NAMES[category]}: share of the book vs the letter's figure",
                     _q2(pct_m.result), stated_p, "percent", "recomputed from the rows, at two decimals")
        if stated_n is not None and isinstance(stated_n.value, Decimal) and book_in is not None:
            _compare(checks, f"{CATEGORY_NAMES[category]}: number of schemes listed vs stated", Decimal(len(members)),
                     stated_n, "schemes", "rows in the letter's sub-table")
        split.append(AnchorCategory(category=category, name=CATEGORY_NAMES[category], investors=len(members),
                                    shares=shares_m, pct=pct_m, stated_shares=_fact(stated_s),
                                    stated_pct=_fact(stated_p), stated_schemes=_fact(stated_n)))

    # --- against the RHP's offer structure and the NSE's post-anchor split -------------------
    _offer_structure_checks(ipo_id, get, _input, book_in, stated_shares, metrics, checks, gaps,
                            offer_shares(ipo_id, by_key.values()))

    return AnchorAnalysis(
        ipo_id=ipo_id, available=bool(rows), allocation_date=fact("anchor_allocation_date"),
        bidding_date=fact("anchor_bidding_date"), offer_open_date=fact("offer_open_date"),
        offer_close_date=fact("offer_close_date"), price=fact("anchor_allocation_price"),
        stated_shares=fact("anchor_shares_allocated"), stated_amount=fact("anchor_total_amount"),
        metrics=metrics, investors=investors, checks=checks, category_split=split,
        classification_rules=dict(CATEGORY_RULES), gaps=gaps)


def _compare(checks: list[AnchorCheck], name: str, computed: Decimal, stated: ExtractedField | None, unit: str,
             note: str) -> None:
    if stated is None or not isinstance(stated.value, Decimal):
        checks.append(AnchorCheck(name=name, computed=computed, stated=None, unit=unit, relation="=", ok=None,
                                  stated_field_id=None, note=f"{note}; the letter's figure is not available"))
        return
    ok = computed == stated.value
    checks.append(AnchorCheck(name=name, computed=computed, stated=stated.value, unit=unit, relation="=", ok=ok,
                              stated_field_id=stated.id,
                              note=note if ok else f"{note}: differs by {computed - stated.value}"))


def _bound(checks: list[AnchorCheck], name: str, actual: Input | None, bound: CalculatedMetric | None,
           relation: str, unit: str, note: str) -> None:
    if actual is None or bound is None or bound.result is None:
        checks.append(AnchorCheck(name=name, computed=bound.result if bound else None,
                                  stated=actual.value if actual else None, unit=unit, relation=relation, ok=None,
                                  stated_field_id=actual.record_id if actual else None,
                                  note=f"{note}; not checked: an input is missing"))
        return
    ok = actual.value <= bound.result if relation == "<=" else actual.value >= bound.result
    checks.append(AnchorCheck(name=name, computed=bound.result, stated=actual.value, unit=unit, relation=relation,
                              ok=ok, stated_field_id=actual.record_id, note=note))


def _offer_structure_checks(ipo_id: UUID, get, inp, book_in: Input | None, stated_shares, metrics, checks,
                            gaps, offer) -> None:
    """The RHP fixes each category as a share of the net offer; the NSE publishes the split in
    shares once the anchor round is done. The relation follows the RHP's wording: a book with
    "not more than 50%" to QIBs (Regulation 6(1)) has floors for the other categories."""
    offered, employee = offer.offered, offer.employee  # fresh issue plus offer for sale, as in the working
    qib_pct, anchor_pct = inp(get("qib_portion_pct")), inp(get("anchor_portion_pct_of_qib"))
    nii_pct, retail_pct = inp(get("nii_portion_pct")), inp(get("retail_portion_pct"))
    if offered is None or employee is None:
        gaps.append("RHP offer size and employee reservation not verified: offer-structure checks skipped")
        return
    net = _metric(ipo_id, "net_offer_shares", "offered_shares - employee_reservation_shares", "shares",
                  {"offered_shares": offered, "employee_reservation_shares": employee},
                  lambda v: v["offered_shares"] - v["employee_reservation_shares"])
    metrics.append(net)
    net_in = Input(net.result, None) if net.result is not None else None
    anchor_letter = inp(stated_shares) if stated_shares is not None else None
    nse_anchor = anchor_letter if anchor_letter is not None else inp(get("anchor_shares_allocated"))
    if net_in is None:
        return
    allowed = None
    if qib_pct is not None and anchor_pct is not None:
        allowed = _metric(ipo_id, "anchor_allowed_shares",
                          "net_offer_shares x qib_portion_pct / 100 x anchor_portion_pct_of_qib / 100", "shares",
                          {"net_offer_shares": net_in, "qib_portion_pct": qib_pct,
                           "anchor_portion_pct_of_qib": anchor_pct},
                          lambda v: v["net_offer_shares"] * v["qib_portion_pct"] / m.HUNDRED
                          * v["anchor_portion_pct_of_qib"] / m.HUNDRED)
        metrics.append(allowed)
    actual_anchor = Input(book_in.value, None) if book_in is not None else nse_anchor
    _bound(checks, "anchor allocation within the anchor portion the RHP allows", actual_anchor, allowed, "<=",
           "shares", "RHP: up to the stated % of the QIB portion may go to anchor investors")

    qib_net, nii, retail = inp(get("qib_shares_net_of_anchor")), inp(get("nii_shares")), inp(get("retail_shares"))
    total_ex = inp(get("total_issue_shares_ex_anchor"))
    if qib_net is None and nii is None and retail is None:
        gaps.append("NSE post-anchor split not read: category checks against the RHP skipped")
        return
    regime_61 = qib_pct is not None and qib_pct.value <= 50  # "not more than 50%" to QIBs
    if qib_pct is not None:
        qib_bound = _metric(ipo_id, "qib_portion_shares", "net_offer_shares x qib_portion_pct / 100", "shares",
                            {"net_offer_shares": net_in, "qib_portion_pct": qib_pct},
                            lambda v: v["net_offer_shares"] * v["qib_portion_pct"] / m.HUNDRED)
        metrics.append(qib_bound)
        qib_total = None
        if qib_net is not None and nse_anchor is not None:
            qib_total = _metric(ipo_id, "qib_shares_incl_anchor", "qib_shares_net_of_anchor + anchor_shares_allocated",
                                "shares", {"qib_shares_net_of_anchor": qib_net, "anchor_shares_allocated": nse_anchor},
                                lambda v: v["qib_shares_net_of_anchor"] + v["anchor_shares_allocated"])
            metrics.append(qib_total)
        _bound(checks, "QIB portion (incl. anchor) vs the RHP's QIB share of the net offer",
               Input(qib_total.result, None) if qib_total and qib_total.result is not None else None, qib_bound,
               "<=" if regime_61 else ">=", "shares",
               "RHP: not more than the stated % of the net offer" if regime_61 else
               "RHP: not less than the stated % of the net offer")
    for label, pct_in, actual in (("Non-institutional portion", nii_pct, nii), ("Retail portion", retail_pct, retail)):
        if pct_in is None:
            continue
        key = label.split()[0].lower()
        bound = _metric(ipo_id, f"{key}_portion_shares", f"net_offer_shares x {key}_portion_pct / 100", "shares",
                        {"net_offer_shares": net_in, f"{key}_portion_pct": pct_in},
                        lambda v, k=key: v["net_offer_shares"] * v[f"{k}_portion_pct"] / m.HUNDRED)
        metrics.append(bound)
        _bound(checks, f"{label} vs the RHP's share of the net offer", actual, bound, ">=" if regime_61 else "<=",
               "shares", "RHP: not less than the stated % of the net offer" if regime_61 else
               "RHP: not more than the stated % of the net offer")
    if total_ex is not None and nse_anchor is not None:
        total = _metric(ipo_id, "issue_shares_incl_anchor", "total_issue_shares_ex_anchor + anchor_shares_allocated",
                        "shares", {"total_issue_shares_ex_anchor": total_ex, "anchor_shares_allocated": nse_anchor},
                        lambda v: v["total_issue_shares_ex_anchor"] + v["anchor_shares_allocated"])
        metrics.append(total)
        if total.result is not None:
            if offer.offered is None:
                checks.append(AnchorCheck(name="NSE issue size plus anchor allocation vs the RHP's offer",
                                          computed=total.result, stated=None, unit="shares", relation="=", ok=None,
                                          stated_field_id=None, note="the categories and the anchor round must add "
                                          "up to the offer; the RHP's shares offered are not verified"))
            else:
                ok = total.result == offer.offered.value
                note = "the categories and the anchor round must add up to the offer (fresh issue + offer for sale)"
                checks.append(AnchorCheck(name="NSE issue size plus anchor allocation vs the RHP's offer",
                                          computed=total.result, stated=offer.offered.value, unit="shares",
                                          relation="=", ok=ok, stated_field_id=None,
                                          note=note if ok else
                                          f"{note}: differs by {total.result - offer.offered.value}"))
