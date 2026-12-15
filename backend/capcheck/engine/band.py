"""Every price-dependent figure at both ends of the price band.

The bank evaluates an IPO at the upper end of the band (the cap price). Exchange data and
other sources are often published at the lower end (the floor price), and the desk converts
them to the cap by hand. Here the working is built at both prices from the same verified
fields, so each figure that depends on the price is shown at the floor and at the cap, with
its formula. A figure a document prints at one end is recomputed at that end and compared,
and its value at the other end comes from the same formula, never from scaling the printed
number.

A metric counts as price-dependent when the price is one of its inputs, so figures added
to the working later (valuation ratios, for example) appear here without further changes.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from capcheck.domain.numbers import Unit
from capcheck.domain.records import CalculatedMetric, ExtractedField
from capcheck.engine import metrics as m
from capcheck.engine.working import PRICE_POINTS, StatedCheck, _stated, build_working, usable

# Figures documents print at a named end of the band: metric -> (field at floor, field at cap).
PRINTED: dict[str, tuple[str, str]] = {
    "market_cap": ("market_cap_at_floor_million", "market_cap_at_cap_million"),
    "offer_size": ("offer_size_at_floor_million", "offer_size_at_cap_million"),
    "pe": ("pe_diluted_at_floor", "pe_diluted_at_cap"),
}
UNITS = {"INR crore": Unit.CRORE, "INR": Unit.RUPEE}


class Printed(BaseModel):
    """A figure a document prints at one end of the band, against the recomputed value."""

    end: str  # floor or cap
    stated: Decimal | None
    unit: str
    computed: Decimal | None  # in the stated unit
    ok: bool | None
    field_id: UUID | None
    file_name: str | None
    page: int | None
    note: str


class BandRow(BaseModel):
    metric: str
    period: str | None
    unit: str
    formula: str
    floor: Decimal | None
    cap: Decimal | None
    change_pct: Decimal | None  # (cap - floor) / floor x 100
    floor_metric: CalculatedMetric
    cap_metric: CalculatedMetric
    printed: list[Printed]
    printed_at: str | None  # "floor", "cap", "both" or None: which ends the documents print
    exception: str | None
    label: str | None = None  # plain-English name and formula, filled in for display
    formula_text: str | None = None


class PriceBand(BaseModel):
    floor_price: Decimal | None
    cap_price: Decimal | None
    used: str  # the end the decision is made at
    width_pct: Decimal | None  # (cap - floor) / floor x 100
    rows: list[BandRow]
    gaps: list[str]


def _depends_on_price(metric: CalculatedMetric) -> bool:
    return "price" in metric.inputs or "price" in metric.formula.replace("_price", "")


def _printed(end: str, check: StatedCheck, fld: ExtractedField | None) -> Printed:
    return Printed(end=end, stated=check.stated, unit=check.unit, computed=check.computed, ok=check.ok,
                   field_id=check.stated_field_id, file_name=fld.source.file_name if fld and fld.source else None,
                   page=fld.source.page if fld and fld.source else None, note=check.note)


def build_band(ipo_id: UUID, fields: Iterable[ExtractedField], used: str = "cap") -> PriceBand:
    fields = list(fields)
    by_key = {(f.field, f.period): f for f in fields}
    floor_w, cap_w = build_working(ipo_id, fields, "floor"), build_working(ipo_id, fields, "cap")
    floor_by = {(x.metric, x.period): x for x in floor_w.metrics}
    gaps = [f"{end} price: not verified" for end, w in (("floor", floor_w), ("cap", cap_w)) if w.price is None]

    rows: list[BandRow] = []
    for cap_m in cap_w.metrics:
        floor_m = floor_by.get((cap_m.metric, cap_m.period))
        if floor_m is None or not (_depends_on_price(cap_m) or _depends_on_price(floor_m)):
            continue
        change = None
        if floor_m.result is not None and cap_m.result is not None and floor_m.result != 0:
            change = (cap_m.result - floor_m.result) / floor_m.result * m.HUNDRED
        printed = []
        for end, metric, name in zip(("floor", "cap"), (floor_m, cap_m), PRINTED.get(cap_m.metric, ()),
                                     strict=False):
            fld = by_key.get((name, None))
            if fld is None or not usable(fld):
                continue
            label = f"{cap_m.metric} at {end} price"
            printed.append(_printed(end, _stated(label, metric.result, UNITS.get(metric.unit), fld,
                                                 f"recomputed at the {end} price"), fld))
        ends = {p.end for p in printed}
        rows.append(BandRow(
            metric=cap_m.metric, period=cap_m.period, unit=cap_m.unit, formula=cap_m.formula,
            floor=floor_m.result, cap=cap_m.result, change_pct=change, floor_metric=floor_m, cap_metric=cap_m,
            printed=printed, printed_at="both" if len(ends) == 2 else (ends.pop() if ends else None),
            exception=cap_m.exception or floor_m.exception))

    width = None
    if floor_w.price and cap_w.price:
        width = (cap_w.price - floor_w.price) / floor_w.price * m.HUNDRED
    if used not in PRICE_POINTS:
        raise ValueError(f"used must be one of {sorted(PRICE_POINTS)}")
    return PriceBand(floor_price=floor_w.price, cap_price=cap_w.price, used=used, width_pct=width, rows=rows,
                     gaps=gaps)
