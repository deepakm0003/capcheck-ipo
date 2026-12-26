"""Printed figures settled by arithmetic over other documents.

A figure one document prints once waits for a person. When it is a product or a difference of
figures already verified in other places (market capitalisation = shares x price), and the
result matches to the last printed digit, the arithmetic is a second, independent confirmation:
nobody needs to look at it again. A mismatch changes nothing here: the value stays with a
person, and the working lists the difference.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from capcheck.domain.numbers import Unit, convert
from capcheck.domain.records import Confidence, ExtractedField, ValidationStatus
from capcheck.engine.working import usable
from capcheck.review import reviewed_by_person

SINGLE = "agreement: single location only"
_MONEY = {u.value: u for u in (Unit.RUPEE, Unit.THOUSAND, Unit.LAKH, Unit.MILLION, Unit.CRORE, Unit.BILLION)}

Values = dict[str, Decimal]


def _offer(price: str) -> Callable[[Values], Decimal]:
    return lambda v: ((v["offer_for_sale_shares"] + v.get("fresh_issue_shares", Decimal(0))) * v[price]
                      - v.get("employee_reservation_shares", Decimal(0)) * v.get("employee_discount", Decimal(0)))


# target, what is computed, fields needed, fields used when a document prints them, the sum
RULES: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...], Callable[[Values], Decimal]], ...] = (
    ("market_cap_at_cap_million", "shares after the offer x cap price", ("post_offer_shares", "price_band_upper"), (),
     lambda v: v["post_offer_shares"] * v["price_band_upper"]),
    ("market_cap_at_floor_million", "shares after the offer x floor price",
     ("post_offer_shares", "price_band_lower"), (), lambda v: v["post_offer_shares"] * v["price_band_lower"]),
    ("offer_size_at_cap_million", "shares offered x cap price, less the employee discount",
     ("offer_for_sale_shares", "price_band_upper"),
     ("fresh_issue_shares", "employee_reservation_shares", "employee_discount"), _offer("price_band_upper")),
    ("offer_size_at_floor_million", "shares offered x floor price, less the employee discount",
     ("offer_for_sale_shares", "price_band_lower"),
     ("fresh_issue_shares", "employee_reservation_shares", "employee_discount"), _offer("price_band_lower")),
    ("anchor_share_premium", "allocation price less face value", ("anchor_allocation_price", "face_value"), (),
     lambda v: v["anchor_allocation_price"] - v["face_value"]),
)


def settle(repo, ipo_id: UUID, records: list[ExtractedField]) -> list[ExtractedField]:
    """The new records, with every single-printing figure the arithmetic now confirms marked verified.
    A figure from an earlier document gets a new version when this document completes its sum."""
    out = list(records)
    now = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    now.update({(f.field, f.period): f for f in out})
    for target, words, needed, optional, compute in RULES:
        f = now.get((target, None))
        if (f is None or reviewed_by_person(f) or f.confidence is not Confidence.AMBER or f.value is None
                or tuple(f.checks_failed) != (SINGLE,) or f.unit not in _MONEY or "ocr" in f.extractors):
            continue
        inputs = {n: now.get((n, None)) for n in (*needed, *optional)}
        if any(inputs[n] is None for n in needed) or any(x is not None and not usable(x) for x in inputs.values()):
            continue  # an input still open, or printed as [●], settles nothing
        present = {n: x for n, x in inputs.items() if x is not None}
        computed = convert(compute({n: Decimal(str(x.value)) for n, x in present.items()}), Unit.RUPEE, _MONEY[f.unit])
        printed = Decimal(str(f.value))
        if computed.quantize(printed) != printed:
            continue
        pages = ", ".join(f"{n.replace('_', ' ')} on page {x.source.page} of {x.source.file_name}"
                          for n, x in present.items() if x.source)
        done = f.model_copy(update={
            "confidence": Confidence.GREEN, "status": ValidationStatus.VERIFIED, "checks_failed": (),
            "checks_passed": (*f.checks_passed, f"identity: {words} ({pages})")})
        if any(r is f for r in out):
            out = [done if r is f else r for r in out]
        else:
            # A stored version is never changed: this is a new record that supersedes it.
            done = done.model_copy(update={"id": uuid4(), "created_at": datetime.now(UTC)})
            out.append(done)
        now[(target, None)] = done
    return out
