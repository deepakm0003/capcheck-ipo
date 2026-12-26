"""How past IPOs did after listing when the same anchor investors were in them.

The history is a data file (ipo_history_v2.yaml). Its prices come from the past-issue tables that SEBI makes
every lead manager print in a prospectus: the opening price on the listing day, and the closing price 30, 90
and 180 days after it beside the benchmark index. Its anchor names come from cited public articles.

Rules that keep it honest:
* only IPOs listed before the one being assessed, and only results already known on that day (no look-ahead);
* every IPO found in those tables, whatever it did, never a chosen list;
* a house is always shown beside all the IPOs whose anchors are known, because the large houses are in most of them;
* a house named in fewer than MIN_IPOS past IPOs gets no record.
It describes the past; it is not a forecast, says nothing about cause, and never changes a policy check.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from statistics import mean, median

import yaml
from pydantic import BaseModel

from capcheck.domain.records import ExtractedField
from capcheck.engine.anchor import AnchorAnalysis
from capcheck.engine.working import usable

HISTORY = Path(__file__).with_name("ipo_history_v2.yaml")
MIN_IPOS = 5
HORIZONS = (30, 90, 180)  # calendar days after listing

# Order matters: an insurer's name holds its fund house's name ("ICICI Prudential Life Insurance").
_HOUSES: tuple[tuple[str, str], ...] = (
    ("Life Insurance Corporation of India", r"life insurance corporation"),
    ("SBI Life Insurance", r"sbi life"),
    ("HDFC Life Insurance", r"hdfc life"),
    ("ICICI Prudential Life Insurance", r"icici prudential life"),
    ("Max Life Insurance", r"max life"),
    ("Kotak Mahindra Life Insurance", r"kotak (?:mahindra )?life"),
    ("Bajaj Life Insurance", r"bajaj (?:allianz )?life"),
    ("LIC Mutual Fund", r"lic (?:mf|mutual)"),
    ("SBI Mutual Fund", r"^sbi\b(?!.*insurance)"),
    ("ICICI Prudential Mutual Fund", r"icici prudential"),
    ("HDFC Mutual Fund", r"hdfc (?:mutual|trustee|mf)|^hdfc\b(?!.*(?:insurance|bank))"),
    ("Nippon India Mutual Fund", r"nippon (?:life )?india"),
    ("Kotak Mutual Fund", r"kotak"),
    ("Axis Mutual Fund", r"axis (?:mutual|mf)"),
    ("Aditya Birla Sun Life Mutual Fund", r"aditya birla sun ?life (?:mutual|trustee|mf)"),
    ("UTI Mutual Fund", r"\buti\b"),
    ("Mirae Asset Mutual Fund", r"mirae"),
    ("Motilal Oswal Mutual Fund", r"motilal oswal"),
    ("WhiteOak Capital", r"white ?oak|ashoka india equity"),
    ("Bandhan Mutual Fund", r"bandhan"),
    ("Tata Mutual Fund", r"tata (?:mutual|mf|trustee)"),
    ("DSP Mutual Fund", r"\bdsp\b"),
    ("Canara Robeco Mutual Fund", r"canara robeco"),
    ("Edelweiss Mutual Fund", r"edelweiss"),
    ("Invesco Mutual Fund", r"invesco"),
    ("Franklin Templeton", r"franklin|templeton"),
    ("Sundaram Mutual Fund", r"sundaram"),
    ("Mahindra Manulife Mutual Fund", r"mahindra manulife"),
    ("Baroda BNP Paribas Mutual Fund", r"baroda bnp"),
    ("HSBC Mutual Fund", r"hsbc (?:mutual|mf)"),
    ("PGIM India Mutual Fund", r"pgim india"),
    ("Goldman Sachs", r"goldman sachs"),
    ("Morgan Stanley", r"morgan stanley"),
    ("JP Morgan", r"jp ?morgan"),
    ("BlackRock", r"black ?rock"),
    ("Fidelity", r"fidelity"),
    ("Nomura", r"nomura"),
    ("Abu Dhabi Investment Authority", r"abu dhabi investment authority"),
    ("Government of Singapore", r"government of singapore|monetary authority of singapore"),
    ("Government Pension Fund Global (Norway)", r"government pension fund global|norges"),
    ("Canada Pension Plan", r"canada pension plan"),
)
_COMPILED = tuple((name, re.compile(pattern, re.I)) for name, pattern in _HOUSES)


class PastIPO(BaseModel):
    company: str
    listed: date
    issue_price: Decimal
    opening_price: Decimal
    change_pct: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
    index_pct: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
    filed_in: int = 1  # how many filed prospectuses print this IPO
    sector: str | None = None
    anchors: list[str] = []
    sources: list[str] = []
    mf_share_pct: Decimal | None = None

    @property
    def opening_gain_pct(self) -> Decimal:
        """Issue price to the opening price on the listing day."""
        return (self.opening_price - self.issue_price) / self.issue_price * 100


class Horizon(BaseModel):
    """The closing price against the issue price, some days after listing."""

    days: int
    ipos: int
    median_change_pct: Decimal | None
    mean_change_pct: Decimal | None
    rose: int
    compared: int  # IPOs whose document also prints the index over the same days
    median_vs_index: Decimal | None  # percentage points: the change less the index's change
    beat_index: int
    beat_low_pct: Decimal | None  # 95% range for the share that beat the index, given so few IPOs (Wilson)
    beat_high_pct: Decimal | None


class Outcome(BaseModel):
    """How a group of past IPOs did."""

    ipos: int
    rose: int  # opened above the issue price
    median_gain_pct: Decimal | None  # issue price to opening price
    mean_gain_pct: Decimal | None = None
    later: list[Horizon] = []

    def after(self, days: int) -> Horizon | None:
        return next((h for h in self.later if h.days == days and h.ipos), None)


class HouseRecord(BaseModel):
    house: str
    book_pct: Decimal  # its share of this issue's anchor book, all its schemes together
    outcome: Outcome | None  # None: named in too few past IPOs
    named_in: list[str]


class SectorRecord(BaseModel):
    sector: str
    outcome: Outcome


class TrackRecord(BaseModel):
    available: bool
    as_of: date | None  # results known on this day only
    sample: Outcome  # past IPOs whose anchors a public article names
    every_ipo: Outcome  # every past IPO in the filed tables
    houses: list[HouseRecord]  # this issue's anchors that the history names, largest holding first
    sectors: list[SectorRecord]
    book_pct_covered: Decimal  # share of the anchor book held by houses with a record
    mf_split_pct: Decimal | None  # the middle mutual fund share in the history
    mf_above: Outcome | None
    mf_below: Outcome | None
    first_listed: date | None
    last_listed: date | None
    limits: list[str]


LIMITS = [
    "Past results as printed in filed prospectuses: opening price on the listing day, then 30, 90 and 180 days.",
    "Public articles name only some of an IPO's anchors, so a house may have been in more of them.",
    "The large houses are in most IPOs. Compare each one with the last two rows, not with zero.",
    "The IPOs that articles covered did better than the rest, so a house's figures are flattered by that too.",
    "A past record describes what happened. It does not show why, and it does not predict this issue.",
]


def house_of(name: str) -> str | None:
    """The house behind an investor's printed name: schemes of one fund house count together."""
    text = re.sub(r"\s+", " ", name)
    return next((house for house, pattern in _COMPILED if pattern.search(text)), None)


@lru_cache(maxsize=1)
def load_history() -> tuple[PastIPO, ...]:
    raw = yaml.safe_load(HISTORY.read_text(encoding="utf-8"))
    return tuple(PastIPO(**row) for row in raw["ipos"])


def opening_day(fields: Iterable[ExtractedField]) -> date | None:
    """The day this issue opens, when it is verified: the record is cut off there."""
    day = next((f for f in fields if f.field == "offer_open_date" and usable(f)), None)
    try:
        return date.fromisoformat(str(day.value)) if day is not None else None
    except ValueError:
        return None


def _wilson(hits: int, n: int) -> tuple[Decimal, Decimal] | tuple[None, None]:
    """95% range for a share, usable for small samples (Wilson score interval)."""
    if not n:
        return None, None
    z, p = Decimal("1.96"), Decimal(hits) / n
    base = 1 + z * z / n
    middle = (p + z * z / (2 * n)) / base
    half = z * (p * (1 - p) / n + z * z / (4 * n * n)).sqrt() / base
    return max(Decimal(0), middle - half) * 100, min(Decimal(1), middle + half) * 100


def outcome(ipos: list[PastIPO], as_of: date | None = None) -> Outcome:
    gains = [i.opening_gain_pct for i in ipos]
    later = []
    for at, days in enumerate(HORIZONS):
        known = [i for i in ipos if i.change_pct[at] is not None
                 and (as_of is None or i.listed + timedelta(days=days) < as_of)]
        changes = [i.change_pct[at] for i in known]
        gaps = [i.change_pct[at] - i.index_pct[at] for i in known if i.index_pct[at] is not None]
        beat = sum(1 for g in gaps if g > 0)
        low, high = _wilson(beat, len(gaps))
        later.append(Horizon(
            days=days, ipos=len(known), median_change_pct=median(changes) if changes else None,
            mean_change_pct=mean(changes) if changes else None, rose=sum(1 for c in changes if c > 0),
            compared=len(gaps), median_vs_index=median(gaps) if gaps else None, beat_index=beat,
            beat_low_pct=low, beat_high_pct=high))
    return Outcome(ipos=len(ipos), rose=sum(1 for g in gains if g > 0), later=later,
                   median_gain_pct=median(gains) if gains else None, mean_gain_pct=mean(gains) if gains else None)


def track_record(anchor: AnchorAnalysis, history: tuple[PastIPO, ...] | None = None,
                 as_of: date | None = None) -> TrackRecord:
    """as_of: the day this issue opens. Nothing that happened on or after it is counted."""
    every = [i for i in (load_history() if history is None else history) if as_of is None or i.listed < as_of]
    past = [i for i in every if i.anchors]
    held: dict[str, Decimal] = {}
    for inv in anchor.investors:
        if not inv.usable or inv.name is None or inv.share_pct is None or inv.share_pct.result is None:
            continue
        house = house_of(str(inv.name.value))
        if house:
            held[house] = held.get(house, Decimal(0)) + inv.share_pct.result
    houses = []
    for house, pct in sorted(held.items(), key=lambda t: (-t[1], t[0])):
        named = [i for i in past if house in i.anchors]
        houses.append(HouseRecord(house=house, book_pct=pct, named_in=[i.company for i in named],
                                  outcome=outcome(named, as_of) if len(named) >= MIN_IPOS else None))
    groups = sorted({i.sector for i in past if i.sector})
    shares = [i for i in past if i.mf_share_pct is not None]
    middle = median([i.mf_share_pct for i in shares]) if len(shares) >= 2 * MIN_IPOS else None
    return TrackRecord(
        available=bool(past and any(h.outcome for h in houses)), as_of=as_of, sample=outcome(past, as_of),
        every_ipo=outcome(every, as_of), houses=houses,
        sectors=[SectorRecord(sector=g, outcome=outcome([i for i in past if i.sector == g], as_of)) for g in groups],
        book_pct_covered=sum((h.book_pct for h in houses if h.outcome), Decimal(0)),
        mf_split_pct=middle,
        mf_above=outcome([i for i in shares if i.mf_share_pct > middle], as_of) if middle is not None else None,
        mf_below=outcome([i for i in shares if i.mf_share_pct <= middle], as_of) if middle is not None else None,
        first_listed=min((i.listed for i in past), default=None),
        last_listed=max((i.listed for i in past), default=None),
        limits=LIMITS)
