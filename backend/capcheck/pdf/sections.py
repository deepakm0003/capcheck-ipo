"""Section locator: maps the RHP's table of contents to physical page ranges.

RHPs follow the SEBI ICDR layout, so the contents page lists every chapter with a
printed page number. Printed numbers differ from physical pages (front matter is not
numbered), so the offset is taken from the page numbers printed on the pages themselves
(majority vote), and every section start is then confirmed by finding its heading on the
page. Unconfirmed sections are flagged instead of guessed.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace

from capcheck.pdf.model import Page
from capcheck.pdf.text import heading_key

_TOC_TITLE = re.compile(r"\bTABLE OF CONTENTS\b|^(?:CONTENTS|INDEX)$")
# A leader can mix the two characters: "OUR BUSINESS…………………..144".
_ENTRY = re.compile(r"^(?P<title>.*?)\s*(?:\.{3,}|…[….]+|\.+…[….]*|_{3,}|\s{2,})\s*(?P<page>\d{1,4})\s*$")
# Some contents pages set the page number after a single space, with no dot leader. The title
# must then end in a letter or a bracket, so a number that is part of the title is not taken
# for the page.
_ENTRY_PLAIN = re.compile(r"^(?P<title>.*?[A-Za-z)\]])\s+(?P<page>\d{1,4})\s*$")
_LEADER_END = re.compile(r"(?:\.{3,}|…[….]+|\.+…[….]*|_{3,})\s*$")  # a leader whose page number is on the next line
# A contents page set as a table gives every cell a line of its own: the title, then the number.
_TABLE_HEAD = re.compile(r"^(?:sections?|contents?|particulars?|titles?|chapters?|(?:sr|s)\.? ?no\.?|"
                         r"page(?: ?nos?\.?)?|[ivxlc]{1,6}\.?|\d{1,3} ?\| ?p ?a ?g ?e|page \d+ of \d+)$", re.I)
_FIGURES = re.compile(r"\d[.,]\d|\d{3}")  # amounts and years: a table of figures, not a title
_MIN_ENTRIES = 3  # fewer than this from the dot-leader form means the page is set another way
_OFFER_ISSUE = {"OFFER": "ISSUE", "ISSUE": "OFFER"}  # RHPs with a fresh issue call the offer "the Issue"
log = logging.getLogger(__name__)
_PART = re.compile(r"^SECTION\s+[IVXLC]+\b")
_FILLER = {"OF", "THE", "AND", "OUR"}
_RESTATED = "RESTATED CONSOLIDATED"
_BASIS_WORDS = frozenset({"RESTATED", "CONSOLIDATED"})
_SEARCH_WINDOW = 3  # pages either side of the predicted start
_INSERTED_PAGES = 90  # restated statements bound in with page numbers of their own
_HEADING_LINES = 15  # a section heading sits near the top of its first page


@dataclass(frozen=True)
class Section:
    title: str
    key: str
    level: int  # 1 = part ("SECTION IV ..."), 2 = chapter
    printed_start: int
    start: int  # 1-based physical page
    end: int  # inclusive
    verified: bool  # heading found on the start page

    def contains(self, page_number: int) -> bool:
        return self.start <= page_number <= self.end


@dataclass(frozen=True)
class SectionMap:
    sections: list[Section]
    toc_page: int
    page_offset: int  # physical = printed + offset
    warnings: tuple[str, ...] = ()  # why the map may be incomplete; shown with the extraction summary

    def find(self, name: str, *, _swapped: bool = False) -> Section | None:
        """Chapter whose title contains the given name (heading-normalised). RHPs word chapter
        titles slightly differently ("SUMMARY OF FINANCIAL INFORMATION"; the restated statements
        are "... FINANCIAL STATEMENTS", "... FINANCIAL INFORMATION" or "... SUMMARY STATEMENTS"),
        so filler words are ignored, and any "RESTATED CONSOLIDATED ..." chapter stands for another.
        An RHP with a fresh issue says "THE ISSUE" and "BASIS FOR ISSUE PRICE" where another says
        "OFFER": the other word is tried when the given one finds nothing."""
        key = heading_key(name)
        other = " ".join(_OFFER_ISSUE.get(w, w) for w in key.split())
        matches = [s for s in self.sections if key in s.key]
        if not matches:  # before the looser forms: "OFFER" alone is also in "OFFER RELATED INFORMATION"
            matches = [s for s in self.sections if other in s.key]
        if not matches:
            matches = [s for s in self.sections if _loose(key) in _loose(s.key)]
        if not matches:  # "SUMMARY OF RESTATED CONSOLIDATED FINANCIAL INFORMATION"
            matches = [s for s in self.sections if _loose(key, _BASIS_WORDS) in _loose(s.key, _BASIS_WORDS)]
        if not matches and key.startswith(_RESTATED):
            matches = [s for s in self.sections if s.key.startswith(_RESTATED)]
        if not matches and key.startswith(_RESTATED):  # "RESTATED FINANCIAL INFORMATION", no basis named
            matches = [s for s in self.sections if s.key.startswith("RESTATED ") and "FINANCIAL" in s.key]
        if not matches and not _swapped and other != key:
            found = self.find(other, _swapped=True)
            return found or self._fallback(key)
        if not matches and not _swapped:
            return self._fallback(key)
        if key in ("THE OFFER", "THE ISSUE") and not any(s.key in (key, other) for s in matches) \
                and (part := self._fallback(key)) is not None:
            return part  # not "OBJECTS OF THE ISSUE"
        matches.sort(key=lambda s: (s.key not in (key, other), -s.level))  # exact first, chapters before parts
        return matches[0] if matches else None

    def _fallback(self, key: str) -> Section | None:
        """Titles worded further from the standard, as many SME prospectuses do: a summary of the
        "RESTATED ... STATEMENTS", a statements chapter named "FINANCIAL INFORMATION OF THE COMPANY",
        a misspelt "BASIS FOR OFFR PRICE"."""
        if key.startswith("SUMMARY") and "FINANCIAL" in key:
            pattern = r"^SUMMARY .*FINANCIAL (?:INFORMATION|STATEMENTS)"
        elif key.startswith(_RESTATED):
            pattern = r"^FINANCIAL (?:INFORMATION|STATEMENTS)\b"
        elif key.startswith("BASIS FOR") and key.endswith("PRICE"):
            pattern = r"^BASIS (?:FOR|OF) (?:.*PRICE|THE (?:ISSUE|OFFER))$"
        elif key in ("THE OFFER", "THE ISSUE"):
            # The contents page sets the part and its first chapter as one entry: "SECTION IV - INTRODUCTION
            # THE ISSUE". The chapter ends where the next one starts.
            part = next((s for s in self.sections if re.search(r"INTRODUCTION,? THE (?:OFFER|ISSUE)$", s.key)), None)
            after = [s.start for s in self.sections if part is not None and s.start > part.start]
            return replace(part, end=min(after) - 1) if part is not None and after else part
        else:
            return None
        return next((s for s in self.sections if s.level == 2 and re.search(pattern, s.key)), None)

    @property
    def unverified(self) -> list[Section]:
        return [s for s in self.sections if not s.verified]


def _loose(key: str, extra: frozenset[str] = frozenset()) -> str:
    return " ".join(w for w in key.split() if w not in _FILLER and w not in extra)


_UNTITLED_ENTRIES = 20


def find_toc_page(pages: Sequence[Page], limit: int = 20) -> Page | None:
    for page in pages[:limit]:
        if any(_TOC_TITLE.search(heading_key(line)) for line in page.lines[:10]):
            return page
    # A contents page printed without its title: nothing else in the front pages sets twenty lines
    # with dot leaders and page numbers.
    for page in pages[:limit]:
        if len(_entries(page.lines, _ENTRY)) >= _UNTITLED_ENTRIES and any(
                _PART.match(heading_key(line)) for line in page.lines):
            return page
    return None


def parse_toc(lines: Sequence[str], *, plain: bool | None = None) -> list[tuple[str, int]]:
    """(title, printed page) pairs. Titles that wrap onto a second line are joined. Entries are
    read in the dot-leader form; a page set with a single space before the number (no leader)
    is read in the plain form when the leader form finds almost nothing. plain forces one form."""
    if plain is None:
        entries = _entries(lines, _ENTRY)
        if len(entries) < _MIN_ENTRIES:
            fallback = _entries(lines, _ENTRY_PLAIN)
            if len(fallback) > len(entries):
                return fallback
        return entries
    return _entries(lines, _ENTRY_PLAIN if plain else _ENTRY)


def uses_plain_entries(lines: Sequence[str]) -> bool:
    """True when the contents page sets its page numbers without dot leaders."""
    return len(_entries(lines, _ENTRY)) < _MIN_ENTRIES < len(_entries(lines, _ENTRY_PLAIN))


def _entries(lines: Sequence[str], entry: re.Pattern[str]) -> list[tuple[str, int]]:
    entries: list[tuple[str, int]] = []
    pending = ""
    for raw in lines:
        line = raw.strip()
        if not line or _TOC_TITLE.search(heading_key(line)):
            continue
        # Some contents pages are set so that the page number, or the leader and the number, are
        # lines of their own.
        if line.isdigit() and len(line) <= 4 and _LEADER_END.search(pending):
            line, pending = f"{pending} {line}", ""
        m = entry.match(line)
        if m is None and _PART.match(heading_key(line)) and (part := _ENTRY_PLAIN.match(line)):
            # "SECTION V – FINANCIAL INFORMATION 172" with no leader: an entry of its own, not the
            # first half of the chapter on the next line.
            entries.append((part.group("title").strip(" ._"), int(part.group("page"))))
            pending = ""
            continue
        if m and m.group("title").strip(" ._") or (m and pending):
            title = f"{pending} {m.group('title')}".strip(" ._")
            entries.append((title, int(m.group("page"))))
            pending = ""
        elif not line.isdigit():
            pending = f"{pending} {line}".strip()
    return entries


def _table_entries(lines: Sequence[str]) -> list[tuple[str, int]]:
    """The table form: one or more lines of title, then a line holding only the page number. Page
    numbers never run backwards, so a number smaller than the last one is not a page."""
    entries: list[tuple[str, int]] = []
    pending = ""
    for raw in lines:
        line = " ".join(raw.split())
        if not line or _TABLE_HEAD.match(line) or _TOC_TITLE.search(heading_key(line)):
            continue
        if line.isdigit() and len(line) <= 4:
            if re.search(r"[A-Za-z]{3}", pending) and not _FIGURES.search(pending) \
                    and int(line) >= (entries[-1][1] if entries else 1):
                entries.append((pending, int(line)))
            pending = ""
        else:
            pending = f"{pending} {line}".strip()
    return entries


def page_offset(pages: Sequence[Page]) -> int:
    votes = Counter(p.number - p.printed_number for p in pages if p.printed_number is not None)
    if not votes:
        raise ValueError("no printed page numbers found; cannot align the contents page")
    return votes.most_common(1)[0][0]


_FIRST_CHAPTERS = 10


def _offset_for(pages: Sequence[Page], entries: Sequence[tuple[str, int]], toc: int) -> int:
    """The offset that puts the most of the first chapters on a page printing their heading.
    Statements bound in part way through shift every page after them, so the commonest offset can
    belong to the back of the document; the first chapters settle which one the contents page
    starts from, and the later shift is followed chapter by chapter. A tie goes to the commonest."""
    entries = entries[:_FIRST_CHAPTERS]
    votes = Counter(p.number - p.printed_number for p in pages if p.printed_number is not None)
    first = page_offset(pages)
    by_number = {p.number: p for p in pages}

    def confirmed(offset: int) -> int:
        return sum(1 for title, printed in entries
                   if (page := by_number.get(printed + offset)) is not None and page.number > toc
                   and _heading_on(page, heading_key(title)))

    best, most = first, confirmed(first)
    if most >= 0.8 * len(entries):
        return first
    for offset, count in votes.most_common(6):
        if count >= 5 and (n := confirmed(offset)) > most:
            best, most = offset, n
    return best


def _heading_on(page: Page, key: str) -> bool:
    top = heading_key(" ".join(page.lines[:_HEADING_LINES]))
    return key in top


def _opens(page: Page, key: str) -> bool:
    """The page opens with this heading: one of its first lines, or two of them read together."""
    top = [heading_key(ln) for ln in page.lines[:6]]
    return key in top or any(f"{a} {b}" == key for a, b in zip(top, top[1:], strict=False))


def locate_sections(pages: Sequence[Page]) -> SectionMap:
    toc = find_toc_page(pages)
    if toc is None:
        raise ValueError("table of contents not found in the first pages")
    lines = list(toc.lines)
    plain = uses_plain_entries(lines)
    nxt = pages[toc.index + 1] if toc.index + 1 < len(pages) else None
    if nxt is not None and not find_toc_page([nxt]) and _continues_toc(nxt.lines, plain):
        lines += nxt.lines  # contents spilling onto a second page
    entries = parse_toc(lines, plain=plain)
    if len(entries) < _MIN_ENTRIES:
        table = _table_entries(toc.lines)
        if len(table) >= _MIN_ENTRIES:
            if nxt is not None and not find_toc_page([nxt]) and len(_table_entries(nxt.lines)) >= _MIN_ENTRIES:
                table = _table_entries([*toc.lines, *nxt.lines])
            entries = table
    offset = _offset_for(pages, entries, toc.number)
    by_number = {p.number: p for p in pages}
    warnings: tuple[str, ...] = ()
    if not entries:
        warnings = (f"the contents page (page {toc.number}) lists no entry that could be read, so no chapter "
                    "is located and every value read from a chapter will be missing",)
        log.warning("contents page %d: no entries read", toc.number)

    located: list[tuple[str, str, int, int, int, bool]] = []
    inserted = 0  # pages with numbers of their own ("F-1") put in before this chapter
    for title, printed in entries:
        key = heading_key(title)
        level = 1 if _PART.match(key) else 2
        predicted = printed + offset + inserted
        # A part heading ("SECTION IV: ABOUT OUR COMPANY") is often a small banner; match the
        # chapter-style remainder when the full key is not on the page.
        probe = re.sub(r"^SECTION [IVXLC]+ ", "", key) if level == 1 else key
        start, verified = predicted, False
        # Never confirm against the contents page itself, which lists every heading.
        near = [page for delta in sorted(range(-_SEARCH_WINDOW, _SEARCH_WINDOW + 1), key=abs)
                if (page := by_number.get(predicted + delta)) and page.number > toc.number]
        # A page that opens with the heading comes before one that only names the chapter near its top.
        page = next((p for p in near if _opens(p, key)), None) \
            or next((p for p in near if _heading_on(p, key) or _heading_on(p, probe)), None)
        if page is not None:
            start, verified = page.number, True
        if not verified:  # the statements are often bound in with their own page numbers
            for n in range(predicted + _SEARCH_WINDOW + 1, predicted + _INSERTED_PAGES + 1):
                if n in by_number and _opens(by_number[n], key):
                    inserted += n - predicted
                    start, verified = n, True
                    break
        if not verified:  # or the contents page counts too many pages: look back to the last chapter
            floor = max([toc.number, *(s for _, _, _, _, s, ok in located if ok)])
            for n in range(predicted - _SEARCH_WINDOW - 1, floor, -1):
                if n in by_number and _opens(by_number[n], key):
                    inserted += n - predicted
                    start, verified = n, True
                    break
        located.append((title, key, level, printed, start, verified))

    last_page = max(by_number)
    sections: list[Section] = []
    for i, (title, key, level, printed, start, verified) in enumerate(located):
        end = last_page
        for _, _, other_level, _, other_start, _ in located[i + 1:]:
            if other_start > start and (level == 2 or other_level == 1):
                end = other_start - 1
                break
        sections.append(Section(title, key, level, printed, start, end, verified))
    return SectionMap(sections, toc.number, offset, warnings)


def _continues_toc(lines: Sequence[str], plain: bool) -> bool:
    """A second contents page. In the plain form any page with lines ending in a number would
    qualify, so most of its lines must then be entries."""
    entries = parse_toc(lines, plain=plain)
    if not plain:
        return bool(entries)
    printed = [ln for ln in lines if ln.strip()]
    return bool(printed) and len(entries) >= 0.5 * len(printed)
