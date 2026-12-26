"""A second printing of a figure the reader found once.

The reader takes each figure from the chapter with most authority. A prospectus prints most of
them again: the key ratios of Basis for Offer Price in Our Business and Management's Discussion,
net asset value and return on net worth in Other Financial Information, the offer's share counts in
the summary. A value found once is therefore looked for on every other page. It is confirmed only
when the page prints the same digits in a row (or a sentence) that the field's own rules recognise,
for the same period: never because the same number happens to appear somewhere.

A page that names the field and the period but prints something else confirms nothing; when any such
page contradicts the value, the value stays with a person.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.candidates import Candidate, FieldSpec, _table_candidates, _text_candidates
from capcheck.extract.verify import _MONEY, FieldResult, _agree, anchor_ok, round_trip_ok
from capcheck.pdf.model import Page
from capcheck.pdf.tables import Table

SINGLE = "agreement: single location only"
# Rows that carry the Basis for Offer Price figures in the other chapters.
_BASIS_LABELS = {
    "ronw_reported": r"(?:restated )?(?:return on (?:average )?net ?worth|ronw)"
                     r"(?: ?\(?(?:in )?%\)?| ?\(ronw\))*(?: ?\*+)?",
    "nav_per_share": r"(?:restated )?(?:net asset value|nav) ?(?:\(nav\) )?per (?:equity )?share.{0,60}",
    "eps_basic": r"(?:restated )?basic (?:earnings? per (?:equity )?share|eps).{0,40}",
    "eps_diluted": r"(?:restated )?diluted (?:earnings? per (?:equity )?share|eps).{0,40}",
}
# Checks that compare a figure the company defines itself with CapCheck's own formula. Once the
# figure is read in two places the reading is settled, and the difference is a note about its
# definition, not a doubt about the reading.
_DEFINITION = re.compile(r"^identity: (?:NAV per share|(?:EBITDA|PAT) margin \(reported\)|EBITDA \(reported\)) = ")


# Who a name belongs to, as the other chapters print it: the role, then the name.
_ROLES = {"brlm_": r"(?:book running )?lead managers?(?: to the (?:offer|issue))?|brlms?",
          "registrar": r"registrar(?: to the (?:offer|issue))?(?: ?(?:/|or) ?registrar)?",
          "company_secretary": r"company secretary(?: (?:and|&) compliance officer)?"}


def _named_in_role(name: str, role: str, pages: Sequence[Page], cited: set[int]) -> int | None:
    """The first other page that prints the role and, within a few words, the whole name, with no
    other company's or person's role between them."""
    words = [re.escape(w) for w in re.findall(r"[A-Za-z0-9&]+", name)]
    if len(words) < 2:
        return None
    full = r"\W+".join(words)
    between = r"(?:(?!registrar|lead manager|secretary|auditor|banker|limited|ltd|director).){0,60}?"
    after = re.compile(rf"\b(?:{role})\b{between}\b{full}\b", re.I)
    # "the BRLMs, i.e., A Limited, B Limited and C Limited": the name anywhere in the list of the role
    listed = re.compile(rf"\b(?:{role})\b[\"”)]*,? (?:to the (?:offer|issue),? )?(?:being|namely|i\.e\.),?:? "
                        rf"(?:(?!registrar|secretary|auditor|banker|syndicate|;).){{0,400}}?\b{full}\b", re.I)
    before = re.compile(rf"\b{full}\b\W{{0,4}}"
                        rf"(?:(?:is|as|being|,|the|our|mr|ms|acting|appointed|has been)\W+){{0,5}}(?:{role})\b", re.I)
    for p in pages:
        if p.number not in cited:
            text = " ".join(p.lines)
            for m in (after.search(text), before.search(text), listed.search(text)):
                if m and not _cut_short(m.group(0), full):
                    return p.number
    return None


# Words that can stand right before a name without being part of it.
_BEFORE_NAME = {"offer", "issue", "name", "mr", "ms", "mrs", "miss", "cs", "ca", "registrar", "manager", "managers",
                "limited", "ltd", "llp", "our", "the", "brlm", "brlms", "officer", "secretary", "issuer", "company"}


def _cut_short(printed: str, full: str) -> bool:
    """The page prints a longer name than the one read ("BIGSHARE SERVICES PRIVATE LIMITED" for a
    reading of "SERVICES PRIVATE LIMITED"): that is another reading, not a second printing."""
    at = re.search(rf"\b{full}\b", printed, re.I)
    word = re.search(r"([\w&]+) $", printed[:at.start()]) if at else None
    return bool(word and word.group(1)[:1].isupper() and word.group(1).lower() not in _BEFORE_NAME)


_OFFICES = {"registered_office": r"registered (?:(?:and|&) corporate )?office",
            "corporate_office": r"(?:registered (?:and|&) )?corporate office"}


def _office_again(address: str, heading: str, pages: Sequence[Page], cited: set[int]) -> int | None:
    """The first other page that prints the whole address, PIN code included, right after the words
    "Registered Office"; punctuation and line breaks do not count."""
    words = re.findall(r"[A-Za-z0-9]+", address)
    if not re.search(r"\b\d{3} ?\d{3}\b", address) or len(words) < 6:
        return None
    full = re.compile(rf"\b{heading}\b(?: (?:of|our|the|company|is|was|situated|located|at|address))*\W+(?:at )?"
                      + r"\W*".join(words) + r"\b", re.I)
    return next((p.number for p in pages if p.number not in cited and full.search(" ".join(p.lines))), None)


_DIN = re.compile(r"^(director_\d\d)_din$")


def _beside(number: str, name: str, pages: Sequence[Page], cited: set[int]) -> int | None:
    """The first other page that prints a director's number within a few words of the whole name."""
    words = [re.escape(w) for w in re.findall(r"[A-Za-z]+", name) if len(w) > 2]
    if not words:
        return None
    full = r"\W+(?:\w\W+)?".join(words)
    near = re.compile(rf"\b{full}\b.{{0,60}}?\b{number}\b|\b{number}\b.{{0,40}}?\b{full}\b", re.I)
    return next((p.number for p in pages if p.number not in cited and near.search(" ".join(p.lines))), None)


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9&]", "", text.lower())


_ROW_REACH = 30.0  # points above and below a number in which a wrapped name of the same table row can stand


def _in_its_row(number: str, name: str, pages: Sequence[Page], cited: set[int]) -> int | None:
    """A table row whose name is wrapped inside its own column ("Rishikesha" / "Thiruvenkata" / "Krishnan"
    beside "Independent Director 00064067"): the whole name, in order, in one narrow column to the left of
    the number, and no other such number nearer to the name."""
    wanted = [_plain(w) for w in name.split() if _plain(w)]
    if len(wanted) < 2:
        return None
    for p in pages:
        if p.number in cited:
            continue
        for at in (w for w in p.words if w.text == number):
            left = sorted((w for w in p.words if w.bbox[2] < at.bbox[0] and abs(w.bbox[1] - at.bbox[1]) <= _ROW_REACH),
                          key=lambda w: (round(w.bbox[1]), w.bbox[0]))
            edge = min((w.bbox[0] for w in left), default=0.0)
            column = [w for w in left if _plain(w.text) in wanted and w.bbox[0] - edge < 110]
            if [_plain(w.text) for w in column] != wanted:
                continue
            middle = (column[0].bbox[1] + column[-1].bbox[1]) / 2
            others = [w for w in p.words if re.fullmatch(r"\d{8}", w.text) and w.text != number]
            if all(abs(w.bbox[1] - middle) > abs(at.bbox[1] - middle) for w in others):
                return p.number
    return None


def _beside_role(name: str, role: str, pages: Sequence[Page], cited: set[int]) -> int | None:
    """A table cell that holds the role ("BRLMs") and, in the next column, the whole name, wrapped over
    lines inside that column."""
    wanted = [_plain(w) for w in name.split() if _plain(w)]
    if len(wanted) < 2:
        return None
    for p in pages:
        if p.number in cited:
            continue
        for start in (w for w in p.words if _plain(w.text) == wanted[0]):
            before = [w for w in p.words if w.bbox[2] <= start.bbox[0] and abs(w.bbox[1] - start.bbox[1]) < 3]
            nearest = max(before, key=lambda w: w.bbox[2], default=None)
            if nearest is None or not re.fullmatch(role, nearest.text, re.I):
                continue
            cell = sorted((w for w in p.words if w.bbox[0] >= start.bbox[0] - 2
                           and -3 < w.bbox[1] - start.bbox[1] < _ROW_REACH),
                          key=lambda w: (round(w.bbox[1]), w.bbox[0]))
            if [_plain(w.text) for w in cell[:len(wanted)]] == wanted:
                return p.number
    return None


def _digits(printed: str) -> str:
    return re.sub(r"[^0-9.]", "", printed)


def confirm_elsewhere(results: Sequence[FieldResult], specs: Sequence[FieldSpec], pages: Sequence[Page],
                      table_on: Callable[[int], Table | None]) -> int:
    """Mark every single-printing value that another page prints again. Returns how many."""
    by_id = {s.id: s for s in specs}
    by_page = {p.number: p for p in pages}
    waiting = [r for r in results if r.value is not None and r.confidence is not Confidence.RED
               and SINGLE in r.checks_failed and r.sources and r.field in by_id]
    if not waiting:
        return 0
    where: dict[str, set[int]] = defaultdict(set)
    wanted = {_digits(r.sources[0].printed) for r in waiting if isinstance(r.value, Decimal)}
    for p in pages:
        for w in p.words:
            d = _digits(w.text)
            if d in wanted:
                where[d].add(p.number)
    names = {r.field.removesuffix("_name"): str(r.value) for r in results
             if r.field.startswith("director_") and r.field.endswith("_name") and r.value}
    done = 0
    for r in waiting:
        spec = by_id[r.field]
        cited = {c.page for c in r.sources}
        if role := next((words for key, words in _ROLES.items() if r.field.startswith(key)), None):
            again = _named_in_role(str(r.value), role, pages, cited) or _beside_role(str(r.value), role, pages, cited)
            if again:
                r.checks_failed.remove(SINGLE)
                r.checks_passed.append(f"agreement: the same name in the same role on page {again}")
                settle_reading(r)
                done += 1
                continue
        if (m := _DIN.match(r.field)) and (who := names.get(m.group(1))):
            number = str(r.sources[0].printed)
            again = _beside(number, who, pages, cited) or _in_its_row(number, who, pages, cited)
            if again:
                r.checks_failed.remove(SINGLE)
                r.checks_passed.append(f"agreement: the same number beside the same name on page {again}")
                settle_reading(r)
                done += 1
            continue
        if r.field in _OFFICES:
            again = _office_again(str(r.value), _OFFICES[r.field], pages, cited)
            if again:
                r.checks_failed.remove(SINGLE)
                r.checks_passed.append(f"agreement: the same address after the same heading on page {again}")
                settle_reading(r)
                done += 1
            continue
        if isinstance(r.value, Decimal) and not r.sources[0].stated_zero:
            on = sorted(where[_digits(r.sources[0].printed)] - cited)
        else:
            on = [p.number for p in pages if p.number not in cited] if spec.kind == "text" else []
        same, other = _printings(r, spec, on, by_page, table_on)
        if not same or other:
            continue
        r.sources = [*r.sources, *same]
        r.checks_failed.remove(SINGLE)
        where_ = ", ".join(str(n) for n in sorted({c.page for c in r.sources}))
        r.checks_passed.append(f"agreement: printed again on another page (pages {where_})")
        done += 1
        settle_reading(r)
    return done


def confirm_timetable(results: Sequence[FieldResult]) -> int:
    """The indicative listing date is printed once. SEBI's T+3 rule fixes it: three working days
    after the offer closes. A date that is exactly that is confirmed by the closing date; any other
    (a holiday between, a misreading) stays with a person."""
    by = {r.field: r for r in results if r.period is None}
    close, listing = by.get("offer_close_date"), by.get("tentative_listing_date")
    if (close is None or listing is None or close.confidence is not Confidence.GREEN or not close.value
            or not listing.value or listing.checks_failed != [SINGLE]):
        return 0
    try:
        day, stated = date.fromisoformat(str(close.value)), date.fromisoformat(str(listing.value))
    except ValueError:
        return 0
    left = 3
    while left:
        day += timedelta(days=1)
        left -= day.weekday() < 5
    if day != stated:
        return 0
    listing.checks_failed.remove(SINGLE)
    listing.checks_passed.append(f"timetable: three working days after the offer closes on {close.value} (SEBI T+3)")
    settle_reading(listing)
    return 1


# The cover's own footnote: "Anchor Investor Bidding Date shall be one Working Day prior to the Bid/Offer
# Opening Date"
_ANCHOR_RULE = re.compile(r"anchor investor (?:bidding date|bid\s*/\s*(?:offer|issue) period)[^.]{0,60}?"
                          r"\bone working day (?:prior to|before) the bid\s*/\s*(?:offer|issue) opening date", re.I)


def confirm_anchor_date(results: Sequence[FieldResult], pages: Sequence[Page]) -> int:
    """The anchor investors' date is printed once. The document's own rule fixes it: one working day
    before the offer opens. Any other date (a holiday between, a misreading) stays with a person."""
    by = {r.field: r for r in results if r.period is None}
    opens, anchor = by.get("offer_open_date"), by.get("anchor_bidding_date")
    if (opens is None or anchor is None or opens.confidence is not Confidence.GREEN or not opens.value
            or not anchor.value or anchor.checks_failed != [SINGLE]):
        return 0
    rule = next((p.number for p in pages[:6] if _ANCHOR_RULE.search(" ".join(p.lines))), None)
    if rule is None:
        return 0
    try:
        day, stated = date.fromisoformat(str(opens.value)), date.fromisoformat(str(anchor.value))
    except ValueError:
        return 0
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    if day != stated:
        return 0
    anchor.checks_failed.remove(SINGLE)
    anchor.checks_passed.append(f"timetable: one working day before the offer opens on {opens.value}, "
                                f"as page {rule} states")
    settle_reading(anchor)
    return 1


_PEER_PE = re.compile(r"^peer_\d\d_pe$")
_PEER_AVERAGE = "identity: peer average P/E = "


def settle_reading(r: FieldResult) -> None:
    """GREEN when nothing is left against the value but a difference of definition. A peer's own P/E,
    read twice, is not in doubt because the RHP's stated average does not follow from its table: that
    difference stays on the average."""
    if _PEER_PE.match(r.field):
        r.checks_failed = [f for f in r.checks_failed if not f.startswith(_PEER_AVERAGE)]
    if any(not _DEFINITION.match(f) for f in r.checks_failed):
        return
    for f in r.checks_failed:
        text = f.removeprefix("identity: ")
        r.checks_passed.append(f"definition: the company's own; {text}")
        note = f"The company's own definition: {text}."
        r.note = f"{r.note} {note}" if r.note else note
    r.checks_failed = []
    r.confidence, r.status = Confidence.GREEN, ValidationStatus.VERIFIED


def _printings(r: FieldResult, spec: FieldSpec, on: Sequence[int], by_page: dict[int, Page],
               table_on: Callable[[int], Table | None]) -> tuple[list[Candidate], list[Candidate]]:
    """Candidates elsewhere for the same field and period: those that agree, those that do not."""
    label = _BASIS_LABELS.get(r.field) if r.period else None
    row_spec = replace(spec, kind="table", label=re.compile(rf"^(?:{label})$", re.I)) if label else spec
    same: list[Candidate] = []
    other: list[Candidate] = []
    for n in on:
        page = by_page[n]
        if r.period is None:
            if spec.kind != "text":
                continue
            found = _text_candidates(spec, page, "ANOTHER PAGE")
        else:
            table = table_on(n) if row_spec.label is not None else None
            hits = _table_candidates(row_spec, table, "ANOTHER PAGE") if table else []
            found = [c for c in hits if c.period == r.period]
        for c in found:
            if c.placeholder or c.value is None:
                continue
            if spec.unit == "money" and c.unit not in _MONEY:
                c = replace(c, unit=r.unit)  # its table prints no unit of its own; the digits must still agree
            if not anchor_ok(c, by_page) or not round_trip_ok(c):
                continue
            (same if _agree([r.sources[0], c])[0] else other).append(c)
    return same[:3], other
