"""Which source wins when documents disagree.

On the clarification call (14 Dec 2026) the bank said exchange data takes precedence, then the
offer documents; aggregator sites are used only when nothing better states the value. CapCheck
uses that order to suggest a value for each conflict. It never applies the suggestion itself:
a person chooses, with a reason, and the choice is a new version of the field.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from capcheck.domain.numbers import Unit, convert
from capcheck.domain.records import SourceReading

# document type -> (rank, authority). A lower rank is the more authoritative source.
RANKS: dict[str, tuple[int, str]] = {
    "nse_post_anchor": (1, "stock exchange"),
    "nse_pre_anchor": (1, "stock exchange"),
    "nse_ratios": (1, "stock exchange"),
    "nse_bid_details": (1, "stock exchange"),
    "rhp": (2, "offer document"),
    "price_band_ad": (2, "offer document"),
    "abridged_prospectus": (2, "offer document"),
    "anchor_letter": (2, "issuer filing with the exchange"),
    "drhp": (3, "draft offer document"),
    "market_snapshot": (4, "market data site"),
    "peer_data": (4, "market data site"),
}
LOWEST = (5, "other source")
OCR_RANK = 4  # a reading of a scan by OCR ranks with market data sites, below any text layer
MONEY = {Unit.RUPEE, Unit.THOUSAND, Unit.LAKH, Unit.MILLION, Unit.CRORE, Unit.BILLION}


def rank(doc_type: str) -> tuple[int, str]:
    return RANKS.get(doc_type, LOWEST)


def ordered(readings: Sequence[SourceReading]) -> tuple[SourceReading, ...]:
    """Best-ranked first (equal ranks keep the order the documents were read in), with the
    suggested reading, if there is one, marked."""
    out = sorted(readings, key=lambda c: c.rank)
    best = suggested(out)
    return tuple(c.model_copy(update={"suggested": i == best}) for i, c in enumerate(out))


def suggested(readings: Sequence[SourceReading]) -> int | None:
    """Index of the one source that outranks every source disagreeing with it, else None.
    Two sources of the same rank that disagree get no suggestion: a person decides unaided."""
    if len(readings) < 2:
        return None
    best = min(c.rank for c in readings)
    top = [i for i, c in enumerate(readings) if c.rank == best]
    values = {_key(readings[i]) for i in top}
    if len(values) != 1:
        return None
    if all(_key(c) == _key(readings[top[0]]) for c in readings):
        return None  # no disagreement left
    return top[0]


def suggestion_text(readings: Sequence[SourceReading]) -> str:
    i = suggested(readings)
    if i is None:
        return "No suggestion: the disagreeing sources rank equally. A person decides."
    c = readings[i]
    beaten = sorted({o.authority for o in readings if _key(o) != _key(c)})
    return (f"Suggested: {c.value} {c.unit or ''} from {c.source.file_name} page {c.source.page} "
            f"({c.authority}, which ranks above {' and '.join(beaten)}). A person must confirm it.").replace("  ", " ")


def _key(c: SourceReading) -> str:
    """Numbers compare as numbers (2 and 2.00 agree) and money in rupees (lakh and crore agree)."""
    if not isinstance(c.value, Decimal):
        return " ".join(str(c.value).split())
    try:
        unit = Unit(c.unit) if c.unit else None
    except ValueError:
        unit = None
    value = convert(c.value, unit, Unit.RUPEE) if unit in MONEY else c.value
    return str(value.normalize())
