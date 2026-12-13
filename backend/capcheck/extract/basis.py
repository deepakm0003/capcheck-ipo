"""Consolidated vs standalone basis, read from the RHP's own statement of it.

Restated financials often mix bases: the latest periods consolidated, an older year
standalone (before subsidiaries existed). Column headers are unreliable for this, so the
basis is taken from the sentence in "Certain Conventions ..." that lists the standalone
statements, and that sentence is cited.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from capcheck.pdf.model import Page
from capcheck.pdf.sections import SectionMap

_STANDALONE = re.compile(
    r"restated standalone statements? of assets and liabilities as at\s+"
    r"(?P<dates>(?:(?:[A-Z][a-z]+\s+\d{1,2},\s+\d{4})(?:,\s*|\s+and\s+)?)+)",
    re.S,
)
# The sentence every RHP's "Certain Conventions" opens with. When no standalone statements are
# listed, it states that all periods are consolidated.
_CONSOLIDATED = re.compile(
    r"derived from (?:the |our )?restated consolidated (?:summary statements|financial (?:information|statements))",
    re.I,
)
_DATE = re.compile(r"([A-Z][a-z]+)\s+\d{1,2},\s+(\d{4})")


@dataclass(frozen=True)
class BasisStatement:
    standalone_periods: frozenset[str]
    page: int
    quote: str


def _period(month: str, year: str) -> str:
    return f"FY{int(year) % 100:02d}" if month == "March" else f"{month[:3]}-{year}"


def find_basis_statement(pages: Sequence[Page], sections: SectionMap) -> BasisStatement | None:
    sec = sections.find("CERTAIN CONVENTIONS")
    search = [p for p in pages if sec and sec.contains(p.number)] or list(pages[:40])
    for page in search:
        text = " ".join(page.lines)
        m = _STANDALONE.search(text)
        if m:
            periods = frozenset(_period(mo, yr) for mo, yr in _DATE.findall(m.group("dates")))
            return BasisStatement(periods, page.number, m.group(0).strip()[:300])
    for page in search:
        text = " ".join(page.lines)
        m = _CONSOLIDATED.search(text)
        if m:
            start = text.rfind(". ", 0, m.start()) + 2 if ". " in text[:m.start()] else 0
            return BasisStatement(frozenset(), page.number, text[start:m.end()].strip()[-300:])
    return None
