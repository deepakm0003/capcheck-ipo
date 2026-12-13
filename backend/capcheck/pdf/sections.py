"""Section locator: maps the RHP's table of contents to physical page ranges.

RHPs follow the SEBI ICDR layout, so the contents page lists every chapter with a
printed page number. Printed numbers differ from physical pages (front matter is not
numbered), so the offset is taken from the page numbers printed on the pages themselves
(majority vote), and every section start is then confirmed by finding its heading on the
page. Unconfirmed sections are flagged instead of guessed.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from capcheck.pdf.model import Page
from capcheck.pdf.text import heading_key

_TOC_TITLE = re.compile(r"\bTABLE OF CONTENTS\b|^CONTENTS$")
_ENTRY = re.compile(r"^(?P<title>.*?)\s*(?:\.{3,}|…{2,}|\s{2,})\s*(?P<page>\d{1,4})\s*$")
_PART = re.compile(r"^SECTION\s+[IVXLC]+\b")
_FILLER = {"OF", "THE", "AND"}
_RESTATED = "RESTATED CONSOLIDATED"
_BASIS_WORDS = frozenset({"RESTATED", "CONSOLIDATED"})
_SEARCH_WINDOW = 3  # pages either side of the predicted start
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

    def find(self, name: str) -> Section | None:
        """Chapter whose title contains the given name (heading-normalised). RHPs word chapter
        titles slightly differently ("SUMMARY OF FINANCIAL INFORMATION"; the restated statements
        are "... FINANCIAL STATEMENTS", "... FINANCIAL INFORMATION" or "... SUMMARY STATEMENTS"),
        so filler words are ignored, and any "RESTATED CONSOLIDATED ..." chapter stands for another."""
        key = heading_key(name)
        matches = [s for s in self.sections if key in s.key]
        if not matches:
            matches = [s for s in self.sections if _loose(key) in _loose(s.key)]
        if not matches:  # "SUMMARY OF RESTATED CONSOLIDATED FINANCIAL INFORMATION"
            matches = [s for s in self.sections if _loose(key, _BASIS_WORDS) in _loose(s.key, _BASIS_WORDS)]
        if not matches and key.startswith(_RESTATED):
            matches = [s for s in self.sections if s.key.startswith(_RESTATED)]
        matches.sort(key=lambda s: (s.key != key, -s.level))  # exact first, chapters before parts
        return matches[0] if matches else None

    @property
    def unverified(self) -> list[Section]:
        return [s for s in self.sections if not s.verified]


def _loose(key: str, extra: frozenset[str] = frozenset()) -> str:
    return " ".join(w for w in key.split() if w not in _FILLER and w not in extra)


def find_toc_page(pages: Sequence[Page], limit: int = 20) -> Page | None:
    for page in pages[:limit]:
        if any(_TOC_TITLE.search(heading_key(line)) for line in page.lines[:10]):
            return page
    return None


def parse_toc(lines: Sequence[str]) -> list[tuple[str, int]]:
    """(title, printed page) pairs. Titles that wrap onto a second line are joined."""
    entries: list[tuple[str, int]] = []
    pending = ""
    for raw in lines:
        line = raw.strip()
        if not line or _TOC_TITLE.search(heading_key(line)):
            continue
        m = _ENTRY.match(line)
        if m and m.group("title").strip(" .") or (m and pending):
            title = f"{pending} {m.group('title')}".strip(" .")
            entries.append((title, int(m.group("page"))))
            pending = ""
        elif not line.isdigit():
            pending = f"{pending} {line}".strip()
    return entries


def page_offset(pages: Sequence[Page]) -> int:
    votes = Counter(p.number - p.printed_number for p in pages if p.printed_number is not None)
    if not votes:
        raise ValueError("no printed page numbers found; cannot align the contents page")
    return votes.most_common(1)[0][0]


def _heading_on(page: Page, key: str) -> bool:
    top = heading_key(" ".join(page.lines[:_HEADING_LINES]))
    return key in top


def locate_sections(pages: Sequence[Page]) -> SectionMap:
    toc = find_toc_page(pages)
    if toc is None:
        raise ValueError("table of contents not found in the first pages")
    lines = list(toc.lines)
    nxt = pages[toc.index + 1] if toc.index + 1 < len(pages) else None
    if nxt is not None and parse_toc(nxt.lines) and not find_toc_page([nxt]):
        lines += nxt.lines  # contents spilling onto a second page
    entries = parse_toc(lines)
    offset = page_offset(pages)
    by_number = {p.number: p for p in pages}

    located: list[tuple[str, str, int, int, int, bool]] = []
    for title, printed in entries:
        key = heading_key(title)
        level = 1 if _PART.match(key) else 2
        predicted = printed + offset
        # A part heading ("SECTION IV: ABOUT OUR COMPANY") is often a small banner; match the
        # chapter-style remainder when the full key is not on the page.
        probe = re.sub(r"^SECTION [IVXLC]+ ", "", key) if level == 1 else key
        start, verified = predicted, False
        # Never confirm against the contents page itself, which lists every heading.
        for delta in sorted(range(-_SEARCH_WINDOW, _SEARCH_WINDOW + 1), key=abs):
            page = by_number.get(predicted + delta)
            if page and page.number > toc.number and (_heading_on(page, key) or _heading_on(page, probe)):
                start, verified = page.number, True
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
    return SectionMap(sections, toc.number, offset)
