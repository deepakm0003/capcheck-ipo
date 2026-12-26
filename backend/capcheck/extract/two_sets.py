"""Two sets of accounts in one document.

A prospectus can print consolidated and standalone statements, or the pro forma figures of businesses it
took over, beside the company's own. Figures of another set look right and add up, so they must be told
apart before a value is verified: here by comparing what the pages print for the same period.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from decimal import Decimal

from capcheck.extract.basis import consolidated_statements, untitled_statements
from capcheck.extract.candidates import Candidate, FieldSpec, _table_candidates
from capcheck.extract.verify import comparable
from capcheck.pdf.model import Page
from capcheck.pdf.tables import Table


def second_set(pages: Sequence[Page], specs: Sequence[FieldSpec], candidates: dict[str, list[Candidate]],
               tables_on: Callable[[int], Table | None]) -> tuple[frozenset[int], frozenset[str]]:
    """The untitled statements, when three or more amounts read from them differ by over one per cent from the
    statements titled consolidated, for the same periods; and the periods those consolidated statements cover."""
    titled = consolidated_statements(pages)
    other = untitled_statements(pages) if titled else frozenset()
    if not other:
        return frozenset(), frozenset()
    apart = 0
    covered: set[str] = set()
    for page in titled:
        table = tables_on(page)
        covered |= {c.period for c in table.columns if c.period} if table else set()
        for spec in specs if table else ():
            if spec.kind != "table" or spec.unit != "money":
                continue
            for c in _table_candidates(spec, table, ""):
                for d in candidates.get(spec.id, []):
                    if d.page in other and d.period == c.period and c.unit == d.unit \
                            and isinstance(c.value, Decimal) and isinstance(d.value, Decimal) \
                            and abs(c.value - d.value) > abs(c.value) / 100:
                        apart += 1
    return (other, frozenset(covered)) if apart >= 3 else (frozenset(), frozenset())


def drop_other_accounts(candidates: dict[str, list[Candidate]], specs: Sequence[FieldSpec],
                        table_on: Callable[[int], Table | None]) -> dict[str, list[Candidate]]:
    """A page can carry another set of accounts (pro forma figures of the businesses taken over, a subsidiary):
    for one period its share capital, its total and its borrowings all differ from the statements read
    elsewhere. An amount read from that page alone, for that period, is not the company's own."""
    money = [s for s in specs if s.kind == "table" and s.unit == "money"]
    names = {s.id for s in money}

    def size(c: Candidate) -> tuple[Decimal, Decimal] | None:
        """As printed, and in one unit: a page can leave its unit out, so the printed figure counts too."""
        value = comparable(c.value, c.unit) if isinstance(c.value, Decimal) else None
        return (c.value, value) if isinstance(c.value, Decimal) and isinstance(value, Decimal) else None

    lone = {(c.page, c.period) for f, found in candidates.items() if f in names for c in found
            if c.period and {d.page for d in found if d.period == c.period} == {c.page}}
    foreign: set[tuple[int, str | None]] = set()
    for page in {p for p, _ in lone}:
        table = table_on(page)
        if table is None:
            continue
        here: dict[tuple[str, str | None], list[tuple[Decimal, Decimal]]] = defaultdict(list)
        for s in money:
            for c in _table_candidates(s, table, ""):
                if (v := size(c)) is not None:
                    here[s.id, c.period].append(v)
        for period in {t for p, t in lone if p == page}:
            apart = same = 0
            for (f, t), mine in here.items():
                others = [v for d in candidates.get(f, []) if d.period == period and d.page != page
                          and (v := size(d)) is not None]
                if t != period or not others:
                    continue
                pairs = [(v[k], own[k]) for v in others for own in mine for k in (0, 1)]
                if any(v == own for v, own in pairs):
                    same += 1
                elif all(abs(v - own) > abs(v) / 100 for v, own in pairs):
                    apart += 1
            if apart >= 3 and not same:
                foreign.add((page, period))
    if not foreign:
        return candidates
    return {f: [c for c in found if f not in names or (c.page, c.period) not in foreign]
            for f, found in candidates.items()}
