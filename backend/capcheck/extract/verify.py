"""Deterministic verification of extracted values. Tiers come only from these checks.

Per value:
  anchor      the printed token is really on the cited page, at the cited box
  round_trip  re-parsing the printed token gives exactly the stored value
  unit        the unit was stated in the document (never assumed)
Across sources:
  agreement   every independent location gives the same amount (after unit conversion)
Across fields:
  identities  published arithmetic holds (Total income = Revenue + Other income, ...),
              allowing only the rounding of two-decimal figures

GREEN  all checks pass and the value is confirmed by a second location or an identity
AMBER  checks pass but the value has a single source, or an identity is off by more than
       rounding (often a definition difference): an analyst reviews
RED    conflict between sources, failed anchor, unknown unit, or not disclosed: left blank
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from capcheck.domain.dates import DateParseError, parse_date
from capcheck.domain.numbers import NumberParseError, Unit, convert, parse_number
from capcheck.domain.records import (
    Basis,
    Confidence,
    Criticality,
    ExtractedField,
    SourceRef,
    ValidationStatus,
)
from capcheck.extract.basis import BasisStatement
from capcheck.extract.candidates import Candidate, FieldSpec, bare, compact_key, loose_key
from capcheck.pdf.model import Page

_MONEY = {Unit.RUPEE, Unit.THOUSAND, Unit.LAKH, Unit.MILLION, Unit.CRORE, Unit.BILLION}
_ROUNDING = Decimal("0.01")  # published figures are rounded to two decimals


def _rounding(figures: Sequence[tuple[Decimal, Unit | None]]) -> Decimal:
    """How far a sum of printed figures may miss its printed total. A statement in whole thousands
    or millions rounds every line to the last digit it prints, so the total may be one of those out."""
    step = max(Decimal(1).scaleb(min(v.as_tuple().exponent, 0)) for v, _ in figures)
    least = min(Decimal(1).scaleb(min(v.as_tuple().exponent, 0)) for v, _ in figures)
    if step == least and step > _ROUNDING and all(u in _MONEY and u is not Unit.RUPEE for _, u in figures):
        return step
    return _ROUNDING * (len(figures) - 1)


def _overlap(a: tuple, b: tuple) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return 0.0 if w <= 0 or h <= 0 or area <= 0 else w * h / area


def anchor_ok(c: Candidate, pages: dict[int, Page]) -> bool:
    page = pages.get(c.page)
    if page is None:
        return False
    pieces = c.printed.split()
    if len(pieces) > 1:  # a date, a name or a sentence spans several words: all sit inside the cited box
        # In reading order: by line, then left to right. (Not by the box's middle: OCR boxes a
        # word with a comma or a descender taller than its neighbours, which put "15," after "2026".)
        inside = sorted((w for w in page.words if _overlap(w.bbox, c.bbox) > 0.8),
                        key=lambda w: (w.line_no, w.bbox[0]))
        # The box of a passage that wraps over lines also holds the rest of its first and last
        # lines, so the printed words must appear in it as one run, not fill it.
        joined = f" {' '.join(bare(w.text) for w in inside)} "
        return f" {' '.join(bare(p) for p in pieces)} " in joined
    inside = [w for w in page.words if _overlap(w.bbox, c.bbox) > 0.8]
    if any(w.text == c.printed for w in inside):
        return True
    # A narrow column can break one figure over two lines ("2,464.9" over "2"): the cited box then holds
    # exactly those two pieces, one under the other.
    if len(inside) == 2:
        top, low = sorted(inside, key=lambda w: w.bbox[1])
        return low.bbox[1] - top.bbox[1] > 4 and top.text + low.text == c.printed
    return False


def round_trip_ok(c: Candidate) -> bool:
    if c.placeholder:
        return True
    if c.stated_zero:  # the printed words state that the amount is nil
        return c.value == 0
    text = c.printed.strip().strip("\"“”").rstrip("#*^,.;")
    if text.startswith("(") and text.endswith("%)"):
        text = f"({text[1:-2]})"
    if text in {"-", "–", "—", "Nil", "nil", "NIL"}:
        return c.value == 0  # nil amount
    if c.value is None:
        return False
    if c.unit is Unit.DATE:
        try:
            return parse_date(c.printed) == c.value
        except DateParseError:
            return False
    if c.unit is Unit.TEXT:
        return isinstance(c.value, str) and loose_key(c.printed) == loose_key(c.value)
    try:
        return parse_number(text.removesuffix("/-")) == c.value
    except NumberParseError:
        return False


def comparable(value: Decimal | str, unit: Unit | None) -> Decimal | str:
    """Amounts in rupees for money, unchanged otherwise, so sources in lakh and crore compare."""
    if isinstance(value, str):
        return value  # a date (ISO) or a name as printed
    return convert(value, unit, Unit.RUPEE) if unit in _MONEY else value


@dataclass
class FieldResult:
    field: str
    period: str | None
    value: Decimal | str | None
    unit: Unit | None
    confidence: Confidence
    status: ValidationStatus
    sources: list[Candidate]
    checks_passed: list[str] = field(default_factory=list)
    checks_failed: list[str] = field(default_factory=list)
    note: str | None = None
    basis: Basis = Basis.NOT_APPLICABLE
    ocr: bool = False  # every source is a page read by OCR: never GREEN until another document agrees

    @property
    def key(self) -> tuple[str, str | None]:
        return self.field, self.period


OCR_ONLY = "ocr: read by OCR of a scan; needs a document with a text layer to agree"


def mark_ocr(results: Sequence[FieldResult], pages: Sequence[Page]) -> None:
    """A value whose every source is an OCR page is marked and held at AMBER. OCR confuses
    glyphs (a rupee sign for a 7), so its reading is evidence only once a text-layer document,
    or a person, agrees. The cross-document check lifts the hold (pipeline/extraction.py)."""
    scanned = {p.number: p for p in pages if p.ocr}
    if not scanned:
        return
    for r in results:
        if r.sources and all(c.page in scanned for c in r.sources):
            r.ocr = True
            if r.value is not None and r.confidence is not Confidence.RED:
                engine = scanned[r.sources[0].page].ocr_engine or "OCR"
                r.checks_passed.append(f"ocr: {engine}, word confidence {_word_confidence(r.sources, scanned)}")
                r.checks_failed.append(OCR_ONLY)
                if r.confidence is Confidence.GREEN:
                    r.confidence, r.status = Confidence.AMBER, ValidationStatus.NEEDS_REVIEW


def _word_confidence(sources: Sequence[Candidate], pages: dict[int, Page]) -> str:
    """The engine's confidence in the cited words, averaged, for the reviewer: "86%"."""
    confs = [w.conf for c in sources for w in pages[c.page].words
             if w.conf is not None and _overlap(w.bbox, c.bbox) > 0.8]
    return f"{sum(confs) / len(confs):.0f}%" if confs else "not reported"


@dataclass(frozen=True)
class Identity:
    name: str
    target: str
    terms: tuple[tuple[int, str], ...]  # (+1 / -1, field)
    applies_to_periods: bool = True
    # Lines that are 0 when the document does not print them (an extra equity line). A line that
    # is printed but unread is not 0: the sum then misses it, so the check cannot pass. With such a
    # line taken as 0, only a match is recorded: a mismatch may be a line CapCheck does not know.
    optional: tuple[str, ...] = ()
    # A mismatch is recorded even when an optional line is not printed: without that line the sum
    # is complete, so a difference is a real one.
    strict: bool = False
    # Other definitions an RHP may use for the same stated figure, each (name, terms). The check
    # passes when the figure matches any of them.
    alternatives: tuple[tuple[str, tuple[tuple[int, str], ...]], ...] = ()
    # The target is a measure the company defines itself (EBITDA): when no known definition fits,
    # only that measure goes to review, not the audited figures it was compared with.
    company_defined: bool = False
    # Holds only for some documents: a match confirms the figures, a mismatch says nothing.
    match_only: bool = False


IDENTITIES = [
    Identity("total income = revenue from operations + other income", "total_income",
             ((1, "revenue_from_operations"), (1, "other_income"))),
    # The RHP's own EBITDA definition (Basis for Offer Price, KPI note 5).
    Identity("EBITDA (reported) = profit before exceptional items and tax + finance costs + depreciation"
             " - other income", "ebitda_reported",
             ((1, "profit_before_exceptional_items_and_tax"), (1, "finance_costs"), (1, "depreciation_amortisation"),
              (-1, "other_income")), company_defined=True,
             alternatives=(("EBITDA (reported) = profit before exceptional items and tax + finance costs"
                            " + depreciation",
                            ((1, "profit_before_exceptional_items_and_tax"), (1, "finance_costs"),
                             (1, "depreciation_amortisation"))),
                           ("EBITDA (reported) = profit before tax + finance costs + depreciation - other income",
                            ((1, "profit_before_tax"), (1, "finance_costs"), (1, "depreciation_amortisation"),
                             (-1, "other_income"))),
                           ("EBITDA (reported) = profit before tax + finance costs + depreciation",
                            ((1, "profit_before_tax"), (1, "finance_costs"), (1, "depreciation_amortisation"))))),
    Identity("profit before exceptional items and tax = total income - total expenses"
             " + share of profit of associates and joint ventures",
             "profit_before_exceptional_items_and_tax",
             ((1, "total_income"), (-1, "total_expenses"), (1, "share_of_associates_profit")),
             optional=("share_of_associates_profit",), strict=True),
    # Many RHPs print no exceptional items, and then no subtotal before them.
    Identity("profit before tax = total income - total expenses", "profit_before_tax",
             ((1, "total_income"), (-1, "total_expenses")), match_only=True),
    Identity("total equity = equity share capital + other equity + instruments entirely equity in nature"
             " + equity shares pending issuance + non-controlling interest", "total_equity",
             ((1, "equity_share_capital"), (1, "other_equity"), (1, "instruments_entirely_equity"),
              (1, "equity_pending_issuance"), (1, "non_controlling_interest")),
             optional=("instruments_entirely_equity", "equity_pending_issuance", "non_controlling_interest")),
    # The balance sheet balances: assets are printed again as "total equity and liabilities".
    Identity("total assets = total equity and liabilities", "total_assets", ((1, "total_equity_and_liabilities"),)),
    Identity("total assets = total liabilities + total equity", "total_assets",
             ((1, "total_liabilities"), (1, "total_equity"))),
    # NSE post-anchor parameters: the category split must add up to the issue.
    Identity("issue size after anchor = QIB (net of anchor) + NII + retail + employee reservation",
             "total_issue_shares_ex_anchor", ((1, "qib_shares_net_of_anchor"), (1, "nii_shares"), (1, "retail_shares"),
                                              (1, "employee_reservation_shares")), applies_to_periods=False),
    Identity("NII = NII above 10 lakh + NII 2 to 10 lakh", "nii_shares",
             ((1, "nii_big_shares"), (1, "nii_small_shares")), applies_to_periods=False),
    Identity("offer for sale = issue size after anchor + anchor allocation", "offer_for_sale_shares",
             ((1, "total_issue_shares_ex_anchor"), (1, "anchor_shares_allocated")), applies_to_periods=False),
    # NSE bid details: the bids by category must add up.
    Identity("shares bid, total = QIB + NII + retail + employees", "total_shares_bid",
             ((1, "qib_shares_bid"), (1, "nii_shares_bid"), (1, "retail_shares_bid"), (1, "employee_shares_bid")),
             applies_to_periods=False),
    Identity("shares bid, NII = NII above 10 lakh + NII 2 to 10 lakh", "nii_shares_bid",
             ((1, "nii_big_shares_bid"), (1, "nii_small_shares_bid")), applies_to_periods=False),
    # The pre-offer shareholding pattern must add up to the issued capital.
    Identity("issued shares = promoter and promoter group + public + employee trust shares", "issued_capital_shares",
             ((1, "promoter_group_shares_pre"), (1, "public_shares_pre"), (1, "employee_trust_shares_pre")),
             applies_to_periods=False),
]


@dataclass(frozen=True)
class Check:
    """A cross-field check that is not a plain sum (ratios, share capital)."""

    name: str
    fields: tuple[str, ...]
    compute: Callable[[dict[str, Decimal]], Decimal]
    target: str
    places: int = 2
    applies_to_periods: bool = True
    # Other definitions an RHP may use for the same stated ratio: (name, fields, compute). The
    # check passes when the stated figure matches any of them.
    alternatives: tuple[tuple[str, tuple[str, ...], Callable[[dict[str, Decimal]], Decimal]], ...] = ()
    # A ratio the company defines itself: a mismatch sends the ratio to review, not its inputs.
    company_defined: bool = False
    match_only: bool = False  # a mismatch says nothing (another document layout), only a match confirms


CHECKS = [
    Check("PAT margin (reported) = PAT / total income x 100", ("pat", "total_income"),
          lambda v: v["pat"] / v["total_income"] * 100, "pat_margin_reported", company_defined=True,
          alternatives=(("PAT margin (reported) = PAT / revenue from operations x 100",
                         ("pat", "revenue_from_operations"),
                         lambda v: v["pat"] / v["revenue_from_operations"] * 100),)),
    Check("EBITDA margin (reported) = EBITDA / revenue from operations x 100", ("ebitda_reported",
          "revenue_from_operations"), lambda v: v["ebitda_reported"] / v["revenue_from_operations"] * 100,
          "ebitda_margin_reported", company_defined=True,
          alternatives=(("EBITDA margin (reported) = EBITDA / total income x 100", ("ebitda_reported", "total_income"),
                         lambda v: v["ebitda_reported"] / v["total_income"] * 100),)),
    Check("pre-offer shares = post-offer shares (offer for sale only, no fresh issue)",
          ("issued_capital_shares",), lambda v: v["issued_capital_shares"], "post_offer_shares", places=0,
          applies_to_periods=False, match_only=True),
    Check("post-offer shares = pre-offer shares + fresh issue", ("issued_capital_shares", "fresh_issue_shares"),
          lambda v: v["issued_capital_shares"] + v["fresh_issue_shares"], "post_offer_shares", places=0,
          applies_to_periods=False),
    Check("paid-up capital before the offer = issued shares x face value", ("issued_capital_shares", "face_value"),
          lambda v: v["issued_capital_shares"] * v["face_value"], "paid_up_capital_pre_offer", places=2,
          applies_to_periods=False),
    Check("paid-up capital after the offer = post-offer shares x face value", ("post_offer_shares", "face_value"),
          lambda v: v["post_offer_shares"] * v["face_value"], "paid_up_capital_post_offer", places=2,
          applies_to_periods=False),
    Check("promoter and promoter group % = their shares / issued shares x 100",
          ("promoter_group_shares_pre", "issued_capital_shares"),
          lambda v: v["promoter_group_shares_pre"] / v["issued_capital_shares"] * 100, "promoter_group_pct_pre"),
    Check("public % = public shares / issued shares x 100", ("public_shares_pre", "issued_capital_shares"),
          lambda v: v["public_shares_pre"] / v["issued_capital_shares"] * 100, "public_pct_pre"),
    Check("promoters' % = promoters' shares / issued shares x 100", ("promoters_shares_pre", "issued_capital_shares"),
          lambda v: v["promoters_shares_pre"] / v["issued_capital_shares"] * 100, "promoters_pct_pre"),
]

# NSE bid details: the times subscribed NSE prints, against shares bid / shares offered.
_SUBSCRIPTION = (
    ("QIB", "qib_shares_bid", "qib_shares_net_of_anchor", "subscription_times_qib"),
    ("NII", "nii_shares_bid", "nii_shares", "subscription_times_nii"),
    ("NII above 10 lakh", "nii_big_shares_bid", "nii_big_shares", "subscription_times_nii_big"),
    ("NII 2 to 10 lakh", "nii_small_shares_bid", "nii_small_shares", "subscription_times_nii_small"),
    ("retail", "retail_shares_bid", "retail_shares", "subscription_times_retail"),
    ("employees", "employee_shares_bid", "employee_reservation_shares", "subscription_times_employee"),
    ("total", "total_shares_bid", "total_issue_shares_ex_anchor", "subscription_times_total"),
)
CHECKS += [
    Check(f"times subscribed, {name} = shares bid / shares offered", (bid, offered),
          lambda v, bid=bid, offered=offered: v[bid] / v[offered], times, applies_to_periods=False)
    for name, bid, offered, times in _SUBSCRIPTION
]


_EXCHANGE = ((re.compile(r"\bNational Stock Exchange of India(?: Limited)?|\bNSE Limited", re.I), "NSE"),
             (re.compile(r"\bBSE Limited", re.I), "BSE"))


# "Pvt Ltd.", "(P) Limited" and "Private Limited" are the same legal ending.
_LEGAL = ((re.compile(r"\bPvt\b\.?|\(P\)", re.I), "Private"), (re.compile(r"\bLtd\b\.?", re.I), "Limited"))


def _name_key(text: str) -> str:
    """A printed name for comparison; an exchange is the same by its full or its short name."""
    for pattern, short in (*_EXCHANGE, *_LEGAL):
        text = pattern.sub(short, text)
    return compact_key(text)


def _one_off(good: list[Candidate]) -> tuple[list[Candidate], list[Candidate]]:
    """An amount printed the same on two pages or more, and once with its last decimal one off (a table of
    ratios rounded on its own): the pages that agree stand, and the odd one is named in the checks."""
    pages = Counter((c.value, c.unit) for c in {(c.page, c.value, c.unit): c for c in good}.values())
    if len(pages) != 2:
        return good, []
    (first, n), (second, m) = pages.most_common()
    if n < 2 or m != 1 or first[1] != second[1] \
            or not isinstance(first[0], Decimal) or not isinstance(second[0], Decimal):
        return good, []
    places = {first[0].as_tuple().exponent, second[0].as_tuple().exponent}
    if places != {-2} or abs(first[0] - second[0]) != Decimal("0.01"):
        return good, []
    return [c for c in good if c.value == first[0]], [c for c in good if c.value == second[0]]


def _last_digit_apart(good: list[Candidate]) -> bool:
    """Every printing has two decimals in the same unit, and they are no more than 0.01 apart."""
    values = [c.value for c in good if isinstance(c.value, Decimal)]
    return len(values) == len(good) and len({c.unit for c in good}) == 1 \
        and all(v.as_tuple().exponent == -2 for v in values) and max(values) - min(values) == Decimal("0.01")


def _agree(cands: list[Candidate]) -> tuple[bool, str]:
    """All printings give the same amount. Where one source prints fewer decimals (78.8 next to
    78.83), they agree if the precise figure rounds to the coarse one; units must then match."""
    values = [c.value for c in cands]
    if any(v is None for v in values):
        return all(v is None for v in values), ""
    units = {c.unit for c in cands}
    if any(isinstance(v, str) for v in values):  # a name printed in capitals on the cover, in title case inside
        # Spacing is ignored: a wrapped column can split one token, so a printing may carry a
        # space the other does not.
        return len({_name_key(str(v)) for v in values}) == 1, ""
    exponents = {v.as_tuple().exponent for v in values}
    if len(exponents) > 1 and len(units) == 1:
        coarse = Decimal(1).scaleb(max(exponents))
        rounded = {v.quantize(coarse, rounding=ROUND_HALF_UP) for v in values}
        places = -max(exponents)
        return len(rounded) == 1, f"; agree at {places} decimal place{'s' if places != 1 else ''}"
    return len({comparable(v, c.unit) for v, c in zip(values, cands, strict=True)}) == 1, ""


# No Indian company earns or is worth this much a share at an IPO: a larger figure is a share count.
_PER_SHARE_LIMIT = Decimal(100_000)
_QUOTE_LIMIT = 2000  # characters a record can cite


def _clip(quote: str, printed: str) -> str:
    """The quote within the limit a record can hold, always with the value itself in it."""
    if len(quote) <= _QUOTE_LIMIT:
        return quote
    at = max(quote.find(printed), 0)
    start = max(0, min(at - 200, len(quote) - _QUOTE_LIMIT))
    return quote[start:start + _QUOTE_LIMIT]


_SAME_ROWS = 3  # figures a page must share with a page that states its unit


def _borrow_unit(candidates: dict[str, list[Candidate]]) -> dict[str, list[Candidate]]:
    """The full statement at the back of a prospectus can leave out its unit where the summary in front
    states it. When the page prints at least three of the same figures, in the same rows and
    years, and none that differ, it is the same statement in the same unit."""
    units: dict[int, set[Unit]] = {}
    shared: dict[int, int] = {}
    differs: set[int] = set()
    for cands in candidates.values():
        for c in cands:
            if c.unit is not None or not isinstance(c.value, Decimal) or c.value == 0:
                continue
            others = [o for o in cands if o.period == c.period and o.unit in _MONEY and isinstance(o.value, Decimal)]
            if not others:
                continue
            same = [o for o in others if o.value == c.value]
            if not same:
                differs.add(c.page)
            elif len(c.value.as_tuple().digits) >= 4:
                shared[c.page] = shared.get(c.page, 0) + 1
                units.setdefault(c.page, set()).update(o.unit for o in same)
    known = {page: next(iter(u)) for page, u in units.items()
             if len(u) == 1 and shared[page] >= _SAME_ROWS and page not in differs}
    if not known:
        return candidates
    return {name: [replace(c, unit=known[c.page]) if c.unit is None and c.page in known else c for c in cands]
            for name, cands in candidates.items()}


def _consensus(spec: FieldSpec, period: str | None, cands: list[Candidate],
               pages: dict[int, Page]) -> FieldResult:
    passed, failed = [], []
    good = []
    # A continued table that does not repeat its unit, printing the same digits as a table that
    # states one, is a second printing of that figure, in that unit.
    stated = {c.printed: c.unit for c in cands if spec.unit == "money" and c.unit in _MONEY
              and isinstance(c.value, Decimal) and len(c.value.as_tuple().digits) >= 5}
    if len(set(stated.values())) == 1:
        cands = [replace(c, unit=stated[c.printed]) if c.unit not in _MONEY and c.printed in stated else c
                 for c in cands]
    for c in cands:
        problems = []
        if not anchor_ok(c, pages):
            problems.append(f"anchor: '{c.printed}' not found at the cited box on page {c.page}")
        if not round_trip_ok(c):
            problems.append(f"round_trip: '{c.printed}' does not re-parse to {c.value}")
        if spec.unit == "money" and c.unit not in _MONEY:
            problems.append(f"unit: no money unit stated for the table on page {c.page}")
        if spec.unit == "rupee" and period and isinstance(c.value, Decimal) and abs(c.value) >= _PER_SHARE_LIMIT:
            problems.append(f"range: '{c.printed}' on page {c.page} is too large for an amount per share")
        if problems:
            failed += problems
        else:
            good.append(c)

    if spec.id == "company_secretary":
        # A line break can cut a printed name short ("Asha Ramesh" of "Asha Ramesh Kulkarni"): the
        # short reading is part of the longer one, not another person.
        full = [str(c.value).split() for c in good if isinstance(c.value, str)]
        good = [c for c in good if not (isinstance(c.value, str) and len(w := c.value.split()) >= 2
                                        and any(len(f) > len(w) and f[:len(w)] == w for f in full))]

    if not good:
        return FieldResult(spec.id, period, None, None, Confidence.RED, ValidationStatus.NEEDS_REVIEW, cands,
                           passed, failed or ["no candidate found"])

    if spec.id == "post_offer_shares":
        # "Up to 1,75,00,000 Equity Shares" is a ceiling: beside a count still printed as [●] it is not
        # read at all, and on its own a person decides.
        ceiling = [c for c in good if re.search(rf"\bup\s*to\s+{re.escape(c.printed)}", c.quote, re.I)
                   and not c.placeholder]
        if any(c.placeholder for c in good):
            good = [c for c in good if c not in ceiling]
        elif ceiling and len(ceiling) == len(good):
            failed.append("ceiling: printed as \"up to\", so it may not be the final count")

    if all(c.placeholder for c in good):
        note = "printed as [●]: not disclosed in this document"
        if spec.primary_source:
            note += f"; primary source is the {spec.primary_source}"
        return FieldResult(spec.id, period, None, None, Confidence.RED, ValidationStatus.MISSING, good,
                           ["anchor", "round_trip"], failed, note)
    good = [c for c in good if not c.placeholder]

    good, rounded = _one_off(good) if spec.unit == "money" else (good, [])
    if rounded:
        passed.append("rounding: " + "; ".join(f"page {c.page} prints {c.printed}, the last digit one off"
                                               for c in rounded))
    agreed, precision_note = _agree(good)
    if not agreed and spec.unit == "money" and _last_digit_apart(good):
        # One printing against another, 0.01 apart: the statement's own figure is shown, and a person decides.
        failed.append("rounding: " + "; ".join(f"p{c.page}: {c.printed}" for c in good))
        good, agreed = [c for c in good if c.value == good[0].value], True
    pages_seen = sorted({c.page for c in good})
    if not agreed:
        detail = "; ".join(f"p{c.page}: {c.printed}" for c in good)
        return FieldResult(spec.id, period, None, None, Confidence.RED, ValidationStatus.CONFLICT, good,
                           ["anchor", "round_trip"], [*failed, f"agreement: sources disagree ({detail})"])

    passed += ["anchor", "round_trip", "unit"]
    # Report the most precise printing; among equals, the first found (sections are searched
    # in order of authority, and max() keeps the first of equal keys).
    # For text, the printing with the fewest spaces: a line wrap can add a space inside a
    # token, never remove one.
    def decimals(c: Candidate) -> int:
        if isinstance(c.value, Decimal):
            return -c.value.as_tuple().exponent
        return -1 - str(c.value).count(" ") if isinstance(c.value, str) else -1

    best = max(good, key=decimals)
    # The record cites the printing whose text holds the stored value: the precise one first.
    good = [best, *(c for c in good if c is not best)]
    locations = len({(c.page, c.bbox) for c in good})
    if locations >= 2:
        where = ", ".join(map(str, pages_seen))
        passed.append(f"agreement: {locations} locations (pages {where}){precision_note}")
        confidence, status = Confidence.GREEN, ValidationStatus.VERIFIED
    elif best.foots:
        passed.append("identity: every line on this side of the balance sheet adds up to the printed total")
        confidence, status = Confidence.GREEN, ValidationStatus.VERIFIED
    else:
        confidence, status = Confidence.AMBER, ValidationStatus.NEEDS_REVIEW
        failed.append("agreement: single location only")
    return FieldResult(spec.id, period, best.value, best.unit, confidence, status, good, passed, failed, spec.note)


def _apply_identities(results: dict[tuple[str, str | None], FieldResult]) -> None:
    def value(f: str, period: str | None) -> tuple[Decimal, Unit | None] | None:
        r = results.get((f, period))
        if r is None or not isinstance(r.value, Decimal) or r.confidence is Confidence.RED:
            return None
        return r.value, r.unit

    def compare(ident: Identity, terms: tuple[tuple[int, str], ...], period: str | None,
                skip: set[str]) -> tuple[list[str], bool, Decimal, Unit | None] | None:
        """(fields used, matches, gap, unit) for one definition, or None when a term is missing."""
        target = value(ident.target, period)
        used = [(sign, f) for sign, f in terms if f not in skip]
        read = [(sign, value(f, period)) for sign, f in used]
        if target is None or not read or any(t is None for _, t in read):
            return None
        total = sum((sign * comparable(t[0], t[1]) for sign, t in read), Decimal(0))
        gap = abs(comparable(target[0], target[1]) - total)
        within = comparable(_rounding([target, *(t for _, t in read if t)]), target[1])
        return [f for _, f in used], gap <= within, gap, target[1]

    def proved_without(target: str, period: str | None) -> set[str]:
        """The figures another sum confirms, one the target has no part in."""
        out: set[str] = set()
        for other in IDENTITIES:
            if other.target == target or any(f == target for _, f in other.terms):
                continue
            absent = {f for _, f in other.terms if f in other.optional and _not_printed(results.get((f, period)))}
            found = compare(other, other.terms, period, absent)
            if found is not None and found[1]:
                out |= {other.target, *found[0]}
        return out

    periods = {p for _, p in results}
    for ident in IDENTITIES:
        for period in periods:
            absent = {f for _, f in ident.terms if f in ident.optional and _not_printed(results.get((f, period)))}
            first = compare(ident, ident.terms, period, absent)
            name, best = ident.name, first
            # An optional line that is printed can still lie outside this sum (a share of associates'
            # profit printed below the subtotal): the sum without it is tried too.
            if (first is None or not first[1]) and (printed := set(ident.optional) - absent):
                without = compare(ident, ident.terms, period, absent | printed)
                if without is not None and without[1]:
                    best = without
            for alt_name, alt_terms in ident.alternatives:
                if best is not None and best[1]:
                    break
                alt = compare(ident, alt_terms, period, set())
                if alt is not None and (best is None or alt[1]):
                    name, best = (alt_name, alt) if alt[1] else (name, best)
            if best is None:
                continue
            used, ok, gap, unit = best
            if not ok and (ident.match_only or (absent and not ident.strict)):
                continue
            fields = [ident.target] if ident.company_defined and not ok else [ident.target, *used]
            if not ok and ident.strict and set(used) <= proved_without(ident.target, period):
                fields = [ident.target]  # total income less total expenses is the printed profit before tax
            _record(results, fields, period, name, ok,
                    f"off by {convert(gap, Unit.RUPEE, unit) if unit in _MONEY else gap} {unit.value if unit else ''}")

    for check in CHECKS:
        for period in (periods if check.applies_to_periods else {None}):
            inputs = {f: value(f, period) for f in check.fields}
            target = value(check.target, period)
            if target is None or any(v is None for v in inputs.values()):
                continue
            try:
                computed = check.compute({f: v[0] for f, v in inputs.items()})
            except ArithmeticError:
                continue
            q = Decimal(1).scaleb(-check.places)
            ok = abs(computed.quantize(q) - target[0].quantize(q)) <= q
            name, fields = check.name, check.fields
            for alt_name, alt_fields, alt_compute in ([] if ok else check.alternatives):
                alt_inputs = {f: value(f, period) for f in alt_fields}
                if any(v is None for v in alt_inputs.values()):
                    continue
                try:
                    alt = alt_compute({f: v[0] for f, v in alt_inputs.items()})
                except ArithmeticError:
                    continue
                if abs(alt.quantize(q) - target[0].quantize(q)) <= q:
                    ok, name, fields, computed = True, alt_name, alt_fields, alt
                    break
            if not ok and check.match_only:
                continue
            _record(results, [check.target] if check.company_defined and not ok else [check.target, *fields],
                    period, name, ok, f"computed {computed.quantize(q)} vs stated {target[0]}")

    # Return on equity on average equity: PAT / ((equity this year + equity last year) / 2) x 100.
    # RHPs define RoE and RoNW in several ways (closing equity, average equity, equity attributable
    # to owners), so a mismatch says nothing and is not recorded; only a match confirms the figures.
    for period in periods:
        prev = _previous_fiscal_year(period)
        if prev is None:
            continue
        pat, eq, eq_prev = value("pat", period), value("total_equity", period), value("total_equity", prev)
        if pat is None or eq is None or eq_prev is None or eq[1] != eq_prev[1] or pat[1] != eq[1]:
            continue
        average = (eq[0] + eq_prev[0]) / 2
        if average <= 0:
            continue
        computed = pat[0] / average * 100
        for target in ("roe_reported", "ronw_reported"):
            stated = value(target, period)
            if stated is None:
                continue
            q = _ROUNDING
            if abs(computed.quantize(q, ROUND_HALF_UP) - stated[0].quantize(q)) <= q:
                name = f"{target.split('_')[0].upper()} = PAT / average of this and last year's total equity x 100"
                _record(results, [target, "pat", "total_equity"], period, name, True, "")
                _record(results, ["total_equity"], prev, name, True, "")


def _previous_fiscal_year(period: str | None) -> str | None:
    """FY26 -> FY25; stub periods (Jun-2026) have no comparable previous full year."""
    if not period or not period.startswith("FY") or not period[2:].isdigit():
        return None
    return f"FY{int(period[2:]) - 1:02d}"


def _record(results: dict, fields: list[str], period: str | None, name: str, ok: bool, detail: str) -> None:
    for f in fields:
        r = results.get((f, period))
        if r is None or r.confidence is Confidence.RED:
            continue
        if ok:
            r.checks_passed.append(f"identity: {name}")
            if r.confidence is Confidence.AMBER and r.checks_failed == ["agreement: single location only"]:
                # An arithmetic identity over independently printed figures is a second confirmation.
                r.checks_failed = []
                r.confidence, r.status = Confidence.GREEN, ValidationStatus.VERIFIED
        else:
            r.checks_failed.append(f"identity: {name} ({detail})")
            if r.confidence is Confidence.GREEN:
                r.confidence, r.status = Confidence.AMBER, ValidationStatus.NEEDS_REVIEW


def _apply_basis(results: dict, specs: Sequence[FieldSpec], statement: BasisStatement | None) -> None:
    table_fields = {s.id for s in specs if s.kind == "table"}
    for (f, period), r in results.items():
        if f not in table_fields or period is None:
            continue
        if statement is None or not statement.covers(period):
            r.checks_failed.append("basis: consolidated/standalone basis not stated in the document")
            # Without the basis, growth could silently mix standalone and consolidated years.
            if r.confidence is Confidence.GREEN:
                r.confidence, r.status = Confidence.AMBER, ValidationStatus.NEEDS_REVIEW
            continue
        standalone = statement.all_standalone or period in statement.standalone_periods
        r.basis = Basis.STANDALONE if standalone else Basis.CONSOLIDATED
        r.checks_passed.append(f"basis: {r.basis.value} (stated on page {statement.page})")
        if standalone and not statement.all_standalone:
            extra = f"{period} figures are standalone; other periods are consolidated (not like-for-like)"
            r.note = f"{r.note} {extra}" if r.note else extra


def verify(specs: Sequence[FieldSpec], candidates: dict[str, list[Candidate]],
           pages: Sequence[Page], basis: BasisStatement | None = None) -> list[FieldResult]:
    by_page = {p.number: p for p in pages}
    results: dict[tuple[str, str | None], FieldResult] = {}
    candidates = _borrow_unit(candidates)
    for spec in specs:
        groups: dict[str | None, list[Candidate]] = defaultdict(list)
        for c in candidates.get(spec.id, []):
            groups[c.period].append(c)
        if not groups:
            results[(spec.id, None)] = FieldResult(spec.id, None, None, None, Confidence.RED,
                                                   ValidationStatus.MISSING, [], [], ["no candidate found"])
        for period, cands in groups.items():
            results[(spec.id, period)] = _consensus(spec, period, cands, by_page)
    _apply_identities(results)
    _apply_basis(results, specs, basis)
    return list(results.values())


def _not_printed(r) -> bool:
    """No line was found for the field at all (not a placeholder, not a conflict)."""
    return r is None or (r.value is None and r.status is ValidationStatus.MISSING and not r.sources)


def to_records(results: Sequence[FieldResult], specs: Sequence[FieldSpec], ipo_id: UUID, document_id: UUID,
               file_name: str) -> list[ExtractedField]:
    crit = {s.id: s.criticality for s in specs}
    supporting = {s.id for s in specs if s.supporting}
    records = []
    for r in results:
        if r.field in supporting and _not_printed(r):
            continue  # a line read only for a check, which this document does not print
        src = r.sources[0] if r.sources else None
        records.append(ExtractedField(
            ipo_id=ipo_id, field=r.field, period=r.period, basis=r.basis,
            # RED values are never written: the field stays blank until a person resolves it.
            value=None if r.confidence is Confidence.RED else r.value,
            unit=r.unit.value if r.unit else None,
            source=SourceRef(document_id=document_id, file_name=file_name, page=src.page, bbox=src.bbox,
                             quote=_clip(src.quote, src.printed)) if src else None,
            extractors=("rules", "ocr") if r.ocr else ("rules",), confidence=r.confidence, status=r.status,
            criticality=Criticality(crit.get(r.field, "critical")), checks_passed=tuple(r.checks_passed),
            checks_failed=tuple(r.checks_failed), note=r.note,
        ))
    return records
