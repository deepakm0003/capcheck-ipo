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
    r"derived from (?:the |our )?restated consolidated (?:summary statements|financial (?:information|statements))"
    # The same statement made by defining the restated information as the Group's: "The restated
    # financial information of our Company and its Subsidiaries (... 'the Group')".
    r"|restated (?:consolidated )?financial (?:information|statements) of (?:our|the) Company"
    r" and its Subsidiar(?:y|ies)",
    re.I,
)
# A company with no subsidiaries can only publish standalone statements. Used only when the
# conventions name neither basis, the document never mentions restated consolidated statements,
# and it either says in so many words that the statements are standalone or that there is no
# joint venture or associate either.
_NO_SUBSIDIARY = re.compile(r"(?:our |the )?Company (?:does not have any|has no) subsidiar(?:y|ies)[^.]{0,40}", re.I)
_STANDALONE_STATED = re.compile(
    r"(?:Company['’]s )?standalone financial statements are presented"
    r"|restated standalone financial (?:information|statements)",
    re.I,
)
# The restated statements said to come from standalone accounts: a company may have a subsidiary it
# does not consolidate (a Section 8 foundation) and still publish standalone statements only.
_FROM_STANDALONE = re.compile(
    r"Restated Financial (?:Information|Statements)[^.]{0,300}?derived from[^.]{0,200}?"
    r"standalone (?:financial )?statements", re.I)
_ANY_CONSOLIDATED = re.compile(
    r"restated consolidated"
    r"|consolidated (?:restated )?financial (?:statements|information) of (?:our|the) (?:Company|Group)",
    re.I,
)
_DATE = re.compile(r"([A-Z][a-z]+)\s+\d{1,2},\s+(\d{4})")


@dataclass(frozen=True)
class BasisStatement:
    standalone_periods: frozenset[str]
    page: int
    quote: str
    all_standalone: bool = False  # the company has no subsidiaries: every period is standalone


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
    return _no_subsidiaries(pages)


def _no_subsidiaries(pages: Sequence[Page]) -> BasisStatement | None:
    texts = [(p.number, " ".join(p.lines)) for p in pages]
    if any(_ANY_CONSOLIDATED.search(t) for _, t in texts):
        return None
    stated = next((n for n, t in texts if _STANDALONE_STATED.search(t)), None)
    for number, text in texts:
        # With neither a subsidiary nor a joint venture there is nothing to consolidate, so the
        # statements are the company's own even when the word "standalone" is not printed.
        m = _NO_SUBSIDIARY.search(text)
        if m and (stated is not None or re.search(r"joint ventures?|associates?", m.group(0), re.I)):
            quote = m.group(0).strip() + (f" (standalone statements stated on page {stated})" if stated else "")
            return BasisStatement(frozenset(), number, quote[:300], all_standalone=True)
    for number, text in texts:
        if m := _FROM_STANDALONE.search(text):
            return BasisStatement(frozenset(), number, m.group(0).strip()[:300], all_standalone=True)
    return None
