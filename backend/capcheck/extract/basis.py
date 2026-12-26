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
from capcheck.pdf.tables import group_rows, read_table

_STANDALONE = re.compile(
    r"restated standalone statements? of assets and liabilities as at\s+"
    r"(?P<dates>(?:(?:[A-Z][a-z]+\s+\d{1,2},\s+\d{4})(?:,\s*|\s+and\s+)?)+)",
    re.S | re.I,
)
# "the restated financial information of our Company on a standalone basis as at and for the years ended
# March 31, 2025 and March 31, 2024"; "Fiscal 2025 and Fiscal 2024 is presented on a standalone basis"
_ALONE_FOR_YEARS = re.compile(
    r"on a standalone basis (?:as at and )?for the (?:financial |fiscal )?years? ended\s+"
    r"(?P<dates>(?:[A-Z][a-z]+\s+\d{1,2},\s+\d{4}(?:,?\s+and\s+|,\s*)?)+)", re.I)
_ALONE_FOR_FISCALS = re.compile(
    r"financial (?:information|statements) for (?P<years>Fiscals? \d{4}(?:(?:,| and|, and)(?: Fiscal)? \d{4})*)"
    r" (?:is|are|has been|have been) (?:presented|prepared) on a standalone basis", re.I)
# "Restated Standalone Financial Information as at and for the Financial Year ended March 31, 2026 and
# stub period ended June 30, 2026 and Restated Consolidated Financial Information for Years ended
# March 31, 2025 and March 31, 2024": each half names its own periods, on whichever page it stands.
_MIXED = re.compile(
    r"restated\s+standalone\s+financial\s+(?:information|statements)(?P<alone>[^.]{0,200}?)\s+and\s+(?:the\s+)?"
    r"restated\s+consolidated\s+financial\s+(?:information|statements)(?P<group>[^.]{0,200})", re.I)
# The sentence every RHP's "Certain Conventions" opens with. When no standalone statements are
# listed, it states that all periods are consolidated.
_CONSOLIDATED = re.compile(
    r"(?:derived|extracted|taken) from (?:the |our )?restated consolidated "
    r"(?:summary statements|financial (?:information|statements))"
    # The same statement made by defining the restated information as the Group's: "The restated
    # financial information of our Company and its Subsidiaries (... 'the Group')".
    r"|restated (?:consolidated )?financial (?:information|statements) of (?:our|the) Company"
    r" and its Subsidiar(?:y|ies)"
    # "derived from our Restated Financial Consolidated Statements"
    r"|derived from (?:the |our )?restated financial consolidated statements",
    re.I,
)
# The definition of the restated statements naming what they are made of: "The Restated Financial statements of
# our Company, which comprises the restated consolidated financial statement of Assets and Liabilities ...".
_DEFINED_AS_GROUP = re.compile(
    r"restated financial (?:statements?|information)[^.]{0,120}?\bcompris(?:es?|ing)\b[^.]{0,20}?"
    r"restated consolidated (?:(?:financial|summary|statements) )*statements? of assets (?:and|&) liabilities"
    r"(?P<rest>.{0,700})", re.I)
# "Restated Financial Statements for the year ended March 31, 2026, 2025 and 2024 on consolidated basis"
_GROUP_ON_BASIS = re.compile(
    r"restated financial (?:information|statements)(?: of our company)?,? for the (?:financial |fiscal )?years? ended"
    r"\s+(?P<years>[A-Z][a-z]+\s+\d{1,2},\s+20\d\d[^.;]{0,80}?) on (?:a )?consolidated basis", re.I)
# "has been prepared basis the Audited Consolidated Financial Statements of the Group as at and for the year ended
# March 31, 2026 and March 31, 2025 and Audited Special Purpose Combined Financial Statements ...":
# consolidated for the years named, and nothing said for the others.
_GROUP_FOR_YEARS = re.compile(
    r"restated (?:consolidated )?financial (?:information|statements)[^.]{0,120}?\b(?:basis|basis of|based on|from)"
    r" (?:the |our )?audited consolidated financial statements of the (?:Group|Company) as (?:at|of) and for the"
    r" (?:financial |fiscal )?years? ended\s+(?P<dates>(?:[A-Z][a-z]+\s+\d{1,2},\s+\d{4}(?:,?\s+and\s+|,\s*)?)+)",
    re.I)
# A company with no subsidiaries can only publish standalone statements. Used only when the
# conventions name neither basis, the document never mentions restated consolidated statements,
# and it either says in so many words that the statements are standalone or that there is no
# joint venture or associate either.
_HAS_NO = r"(?:our |the )?Company (?:does not have (?:any|a)|has no)"
# The auditors' own note under the restated statements, dated to the last balance sheet: a subsidiary
# formed after that date is not in the figures.
_NONE_AT_REPORTING_DATE = re.compile(
    _HAS_NO + r" holding (?:company )?or subsidiary company as (?:at|on) the reporting date", re.I)
_NO_SUBSIDIARY = re.compile(_HAS_NO + r" subsidiar(?:y|ies)[^.]{0,40}", re.I)
_NO_ASSOCIATE = re.compile(_HAS_NO + r" (?:joint ventures?|associates?)", re.I)
# The auditors' own title for the statements: "examination report on restated standalone financial ..."
_STANDALONE_REPORT = re.compile(r"report on (?:the )?restated standalone financial (?:information|statements?)", re.I)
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
    r"restated consolidated(?! basis)"  # "on a restated consolidated basis": SEBI's eligibility test, quoted
    r"|consolidated (?:restated )?financial (?:statements|information) of (?:our|the) (?:Company|Group)",
    re.I,
)
# The auditors' examination report names the statements they examined and every period in them: "We have
# examined the attached Restated Consolidated Financial Information of ... comprising the Restated
# Consolidated Statement of Assets and Liabilities as at June 30, 2026, March 31, 2026 ...".
_EXAMINED = re.compile(
    r"\bexamined the (?:attached|accompanying) restated consolidated financial (?:information|statements)"
    r"(?P<scope>.{0,1200})", re.I)
# The titles the restated statements themselves carry. A company that states it has no subsidiary and
# prints no statement titled consolidated has nothing to consolidate: a stock phrase elsewhere ("the
# Restated Consolidated Financial Information" in the KPI notes, SEBI's "on a restated consolidated
# basis" test) does not change whose figures the statements are.
_CONSOLIDATED_TITLE = re.compile(
    r"consolidated (?:restated )?(?:summary )?(?:statements? of (?:assets|profit|cash)|balance sheet)"
    r"|restated (?:summary )?statements? of consolidated (?:assets|profit|cash)", re.I)
# A statement's own title, whichever set it belongs to: seen, it shows that the titles were read.
_STATEMENT_TITLE = re.compile(r"\bstatements? of (?:assets (?:and|&) liabilities|profits? (?:and|&) loss(?:es)?)", re.I)
_OF_THE_GROUP = re.compile(
    r"consolidated (?:restated )?(?:summary )?financial (?:information|statements) of the Group", re.I)
_HAS_NONE_AT_ALL = re.compile(
    r"\b(?:Company|we|issuer) (?:does not|do not|don['’]?t|has no|have no)(?: have| possess)?"
    r"(?: (?:any|a|an|or|and|nor|holding|parent|associates?|joint|ventures?|group|company|companies|entity"
    r"|entities)[,/]?){0,8} subsidiar(?:y|ies)\b"
    r"(?!(?:[^.]{0,60})\b(?:except|other than)\b)", re.I)
_DATE = re.compile(r"([A-Z][a-z]+)\s+\d{1,2},\s+(\d{4})")
# "derived from our Restated Financial Statements on Consolidated basis for the period ended December 31, 2025 and
# for the Financial Year ended March 31, 2025 and Restated Financial Statement on Standalone Basis for ... ".
_ON_EACH_BASIS = re.compile(
    r"on (?:a )?consolidated basis for (?P<group>[^;]{0,220}?)\s+and (?:the |our )?restated financial"
    r" (?:information|statements?) on (?:a )?standalone basis for (?P<alone>[^;]{0,260}?)(?: in accordance\b|\.(?!\d))",
    re.I)
# "Restated Financial Statements: The Restated Consolidated Financial Statements of our Company for the period ..."
_DEFINED_CONSOLIDATED = re.compile(
    r"\brestated financial (?:(?:statements?|information) )?the restated consolidated financial"
    r" (?:information|statements) of (?:our|the) Company for the (?:period|year|financial)(?P<rest>.{0,500})", re.I)
_STATEMENT_HEAD = re.compile(
    r"^(?:annexure\s*[-–:]?\s*\w{1,4}\s*[-–:]?\s*)?(?:summary (?:of )?)?(?:the )?(?:(?:restated|standalone) ){1,2}"
    r"(?:summary )?statements? of (?:assets?|profit|cash)", re.I)
# "the Restated Consolidated Statement of Assets and Liabilities for the period/year ended September 30, 2025,
# March 31, 2025 ... and Restated Standalone Statement of Assets and Liabilities for the year ended March 31, 2023":
# the definition names every statement with its basis and its periods. A page break may fall inside a title.
_NAMED_STATEMENT = re.compile(
    r"restated (?P<kind>consolidated|standalone)(?: summary)?(?: \d{1,3})?(?: Term Description)? statements?"
    r"(?: statement)? of (?:assets (?:and|&) liabilities|profits? (?:and|&) loss(?:es)?)", re.I)


@dataclass(frozen=True)
class BasisStatement:
    standalone_periods: frozenset[str]
    page: int
    quote: str
    all_standalone: bool = False  # the company has no subsidiaries: every period is standalone
    # Pages that print the other set, when a document prints its statements twice (consolidated and
    # standalone): their figures are not a second printing of these.
    other_set: frozenset[int] = frozenset()
    # When the statement names the consolidated years only: any other period stays without a basis.
    only_periods: frozenset[str] = frozenset()

    def covers(self, period: str) -> bool:
        return not self.only_periods or period in self.only_periods


def _period(month: str, year: str) -> str:
    return f"FY{int(year) % 100:02d}" if month == "March" else f"{month[:3]}-{year}"


def find_basis_statement(pages: Sequence[Page], sections: SectionMap) -> BasisStatement | None:
    sec = sections.find("CERTAIN CONVENTIONS")
    front = list(pages[:40])
    search = [p for p in pages if sec and sec.contains(p.number)] or front
    # The definitions at the front can list the standalone years the conventions leave out.
    for page in [*search, *(p for p in front if p not in search)]:
        text = " ".join(page.lines)
        m = _STANDALONE.search(text)
        if m:
            periods = frozenset(_period(mo, yr) for mo, yr in _DATE.findall(m.group("dates")))
            return BasisStatement(periods, page.number, m.group(0).strip()[:300])
    if found := _statements_named(front):
        return found
    if found := _on_each_basis(pages, front):
        return found
    if found := _both_sets(pages) or _years_alone([*search, *(p for p in front if p not in search)]):
        return found
    if found := _column_labels(pages):
        return found
    for page in search:
        text = " ".join(page.lines)
        m = _CONSOLIDATED.search(text)
        if m:
            start = text.rfind(". ", 0, m.start()) + 2 if ". " in text[:m.start()] else 0
            return BasisStatement(frozenset(), page.number, text[start:m.end()].strip()[-300:])
    return _mixed(pages) or _examined(pages) or _defined(front) or _no_subsidiaries(pages, sections)


def _defined(pages: Sequence[Page]) -> BasisStatement | None:
    """The definition at the front: the restated statements are the consolidated ones, for every period or
    for the years it names."""
    for page in pages:
        text = " ".join(page.lines)
        if (m := _DEFINED_CONSOLIDATED.search(text)) and "standalone" not in m.group("rest").lower():
            return BasisStatement(frozenset(), page.number, " ".join(m.group(0).split())[:300])
        if (m := _DEFINED_AS_GROUP.search(text)) and "standalone" not in m.group("rest").lower():
            return BasisStatement(frozenset(), page.number, " ".join(m.group(0).split())[:300])
        if m := _GROUP_FOR_YEARS.search(text):
            years = frozenset(_period(mo, yr) for mo, yr in _DATE.findall(m.group("dates")))
            return BasisStatement(frozenset(), page.number, " ".join(m.group(0).split())[:300], only_periods=years)
        if (m := _GROUP_ON_BASIS.search(text)) and "standalone" not in m.group("years").lower() \
                and re.match(r"March\b", m.group("years"), re.I):
            years = frozenset(f"FY{y}" for y in re.findall(r"\b20(\d\d)\b", m.group("years")))
            return BasisStatement(frozenset(), page.number, " ".join(m.group(0).split())[:300], only_periods=years)
    return None


def _statements_named(pages: Sequence[Page]) -> BasisStatement | None:
    """The definition of the restated financial information, when it lists consolidated statements for
    some periods and standalone ones for the others. No period may be listed as both."""
    for i, page in enumerate(pages):
        own = " ".join(page.lines)
        text = " ".join([own, *(pages[i + 1].lines if i + 1 < len(pages) else [])])
        named: dict[str, set[str]] = {"consolidated": set(), "standalone": set()}
        first = last = None
        for m in _NAMED_STATEMENT.finditer(text):
            if first is None and m.start() >= len(own):
                break  # it starts on the next page, which is read on its own
            first, at = first if first is not None else m.start(), m.end()
            # the dates that follow the title directly, each close to the one before
            while (d := _DATE.search(text, at)) and d.start() - at <= (90 if at == m.end() else 12):
                named[m.group("kind").lower()].add(_period(*d.groups()))
                at = last = d.end()
        alone, group = named["standalone"], named["consolidated"]
        if alone and group and not alone & group:
            return BasisStatement(frozenset(alone), page.number, " ".join(text[first:last].split())[:300])
    return None


def _years_alone(pages: Sequence[Page]) -> BasisStatement | None:
    """A sentence that names the years shown on a standalone basis; the others are consolidated."""
    for page in pages:
        text = " ".join(page.lines)
        if m := _ALONE_FOR_YEARS.search(text):
            years = {_period(mo, yr) for mo, yr in _DATE.findall(m.group("dates"))}
        elif m := _ALONE_FOR_FISCALS.search(text):
            years = {f"FY{int(y) % 100:02d}" for y in re.findall(r"\d{4}", m.group("years"))}
        else:
            continue
        if years:
            return BasisStatement(frozenset(years), page.number, " ".join(m.group(0).split())[:300])
    return None


def _on_each_basis(pages: Sequence[Page], front: Sequence[Page]) -> BasisStatement | None:
    """Both sets printed, the consolidated one for fewer periods: the periods only the standalone set covers
    are standalone, and the pages of that set give nothing for the others."""
    for page in front:
        m = _ON_EACH_BASIS.search(" ".join(page.lines))
        if m is None:
            continue
        group = {_period(mo, yr) for mo, yr in _DATE.findall(m.group("group"))}
        alone = {_period(mo, yr) for mo, yr in _DATE.findall(m.group("alone"))}
        if group and alone - group:
            return BasisStatement(frozenset(alone - group), page.number, " ".join(m.group(0).split())[:300],
                                  other_set=untitled_statements(pages) if alone & group else frozenset())
    return None


def untitled_statements(pages: Sequence[Page]) -> frozenset[int]:
    """Pages that open with a restated statement and never say "consolidated"."""
    return frozenset(p.number for p in pages if any(_STATEMENT_HEAD.match(" ".join(ln.split())) for ln in p.lines[:8])
                     and "consolidated" not in " ".join(p.lines).lower())


def consolidated_statements(pages: Sequence[Page]) -> frozenset[int]:
    """Pages that open with a profit and loss statement or a balance sheet titled consolidated."""
    out = set()
    for page in pages:
        for line in page.lines[:8]:
            m = _TITLE.match(" ".join(line.split()))
            if m and (m.group("a") or m.group("b") or m.group("c")).lower() == "consolidated" \
                    and m.group("what").lower() != "cash":
                out.add(page.number)
    return frozenset(out)


_TITLE = re.compile(r"^(?:annexure\s*[-–:]?\s*\w{1,4}\s*[-–:]?\s*)?(?:summary (?:of )?)?(?:the )?"
                    r"(?:restated (?P<a>standalone|consolidated)|(?P<b>standalone|consolidated) restated"
                    r"|(?P<c>standalone|consolidated)(?= .{10,60}\bas restated\b))"
                    r" (?:summary )?statement of (?P<what>assets|profit|cash)", re.I)


def _both_sets(pages: Sequence[Page]) -> BasisStatement | None:
    """A document that prints its statements twice, under a consolidated title and a standalone one:
    the consolidated set is the group's, and the standalone pages are left aside."""
    titled: dict[tuple[str, str], list[int]] = {}
    for page in pages:
        for line in page.lines[:8]:
            if m := _TITLE.match(" ".join(line.split())):
                kind = (m.group("a") or m.group("b") or m.group("c")).lower()
                titled.setdefault((kind, m.group("what").lower()), []).append(page.number)
                break
    for what in ("profit", "assets"):
        group, alone = titled.get(("consolidated", what)), titled.get(("standalone", what))
        if group and alone:
            other = frozenset(n for (kind, _), ns in titled.items() if kind == "standalone" for n in ns)
            return BasisStatement(frozenset(), group[0], f"the restated consolidated statement (page {group[0]}) and "
                                  f"the restated standalone statement (page {alone[0]}) are printed separately",
                                  other_set=other)
    return None


def consolidated_pages(pages: Sequence[Page], statement: BasisStatement) -> frozenset[int]:
    """In a document that prints both sets, the pages whose tables may be read as the group's: those that say
    "consolidated" and never "standalone", and the page a statement runs on to. Management's discussion of the
    standalone figures would otherwise be read as a second, different, printing of the group's."""
    out: set[int] = set()
    named = False  # the page before says consolidated itself
    for page in pages:
        text = " ".join(page.lines).lower()
        alone = page.number in statement.other_set or "standalone" in text
        group = not alone and "consolidated" in text
        if group or (named and not alone):
            out.add(page.number)
        named = group
    return frozenset(out)


def neutral_pages(pages: Sequence[Page], statement: BasisStatement) -> frozenset[int]:
    """The other pages that name neither set: their figures may be either one's."""
    group = consolidated_pages(pages, statement)
    return frozenset(p.number for p in pages if p.number not in group and p.number not in statement.other_set
                     and "standalone" not in " ".join(p.lines).lower())


_COLUMN_BASIS = re.compile(r"^\((consolidated|standalone)\)$", re.I)
_COLUMN_YEAR = re.compile(r"^20\d\d$")


def _column_labels(pages: Sequence[Page]) -> BasisStatement | None:
    """Tables whose column headings carry the basis under each year ("Fiscal 2025 (Consolidated)",
    "Fiscal 2024 (Standalone)"). Three pages must give the same reading, and none another."""
    seen: dict[frozenset[str], list[int]] = {}
    for page in pages:
        marks = [(m.group(1).lower(), w) for w in page.words if (m := _COLUMN_BASIS.match(w.text))]
        if len({kind for kind, _ in marks}) < 2:
            continue
        top = min(w.bbox[1] for _, w in marks)
        years = [w for w in page.words if _COLUMN_YEAR.match(w.text) and top - 45 <= w.bbox[1] <= top + 4]
        alone: set[str] = set()
        group: set[str] = set()
        for kind, w in marks:
            if w.bbox[1] > top + 45 or not years:
                continue
            x = (w.bbox[0] + w.bbox[2]) / 2
            near = min(years, key=lambda y: abs((y.bbox[0] + y.bbox[2]) / 2 - x))
            if abs((near.bbox[0] + near.bbox[2]) / 2 - x) < 30:
                fiscal = any(v.text.lower() == "fiscal" and abs(v.bbox[1] - near.bbox[1]) < 3
                             and 0 <= near.bbox[0] - v.bbox[2] < 12 for v in page.words)
                if fiscal:  # a part-year heading ("June 30, 2026") carries no single year word to go by
                    (alone if kind == "standalone" else group).add(f"FY{int(near.text) % 100:02d}")
        if alone and group and not alone & group:
            seen.setdefault(frozenset(alone), []).append(page.number)
    for page in pages:
        if spans := _spanning_labels(page):
            seen.setdefault(spans, []).append(page.number)
    if len(seen) == 1:
        (alone, on), = seen.items()
        if len(on) >= 3:
            return BasisStatement(alone, on[0], "column headings marked (Consolidated) and (Standalone) on pages "
                                  + ", ".join(map(str, on[:5])))
    return None


_HEADING_YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")
_SPANNING = re.compile(r"^(?:on (?:a )?)?(consolidated|standalone)(?: basis)? (?:on (?:a )?)?(consolidated|standalone)"
                       r"(?: basis)?$", re.I)


def _spanning_labels(page: Page) -> frozenset[str] | None:
    """"On Consolidated Basis" and "On Standalone Basis" on one line, each over (or under) several dates: the
    periods of the columns on the standalone side."""
    if "standalone" not in page.text.lower():
        return None
    for line in group_rows(page.words):
        m = _SPANNING.match(" ".join(w.text for w in line))
        if m is None or m.group(1).lower() == m.group(2).lower():
            continue
        second = [k for k, w in enumerate(line) if w.text.lower() in {"consolidated", "standalone"}][1]
        if line[second - 1].text.lower() in {"on", "a"}:
            second -= 1
        table = read_table(page)
        if table is None or len(table.columns) < 2 or any(c.period is None for c in table.columns):
            return None
        # Each label is centred over its own columns: the split is where both centres fit.
        top = line[0].bbox[1]
        centres: list[float] = []
        for column in table.columns:
            years = [w for w in page.words if _HEADING_YEAR.search(w.text) and abs(w.bbox[1] - top) <= 40
                     and abs(w.bbox[2] - column.right) <= 45]
            if not years:
                return None
            near = min(years, key=lambda w: abs(w.bbox[2] - column.right))
            centres.append((near.bbox[0] + near.bbox[2]) / 2)
        first = (line[0].bbox[0] + line[second - 1].bbox[2]) / 2
        last = (line[second].bbox[0] + line[-1].bbox[2]) / 2
        off = {k: abs(first - (centres[0] + centres[k - 1]) / 2) + abs(last - (centres[k] + centres[-1]) / 2)
               for k in range(1, len(centres))}
        split = min(off, key=lambda k: off[k])
        if off[split] > 15:
            return None
        side = table.columns[split:] if m.group(2).lower() == "standalone" else table.columns[:split]
        return frozenset(c.period for c in side if c.period)
    return None


def _examined(pages: Sequence[Page]) -> BasisStatement | None:
    """The auditors' report on consolidated statements, when it covers at least two periods and does
    not also speak of standalone ones."""
    for page in pages:
        m = _EXAMINED.search(" ".join(page.lines))
        if m and len(set(_DATE.findall(m.group("scope")))) >= 2 and "standalone" not in m.group("scope").lower():
            return BasisStatement(frozenset(), page.number, " ".join(m.group(0).split())[:300])
    return None


def _mixed(pages: Sequence[Page]) -> BasisStatement | None:
    """One sentence that gives some periods as standalone and the others as consolidated."""
    for page in pages:
        for m in _MIXED.finditer(" ".join(page.lines)):
            alone = {_period(mo, yr) for mo, yr in _DATE.findall(m.group("alone"))}
            group = {_period(mo, yr) for mo, yr in _DATE.findall(m.group("group"))}
            if alone and group and not alone & group:
                return BasisStatement(frozenset(alone), page.number, " ".join(m.group(0).split())[:300])
    return None


def _no_subsidiaries(pages: Sequence[Page], sections: SectionMap) -> BasisStatement | None:
    texts = [(p.number, " ".join(p.lines)) for p in pages]
    # The two sentences stand under neighbouring headings, so the second may fall on the next page.
    alone = next((n for i, (n, t) in enumerate(texts) if _NO_SUBSIDIARY.search(t)
                  and any(_NO_ASSOCIATE.search(u) for _, u in texts[i:i + 2])), None)
    report = next((n for n, t in texts if _STANDALONE_REPORT.search(t)), None)
    summary = sections.find("SUMMARY FINANCIAL INFORMATION")
    if alone is not None and report is None and summary is not None:
        own = " ".join(t for n, t in texts if summary.contains(n))
        if own and "consolidated" not in own.lower():
            return BasisStatement(frozenset(), alone, "no subsidiaries or associates (the summary "
                                  f"statements on page {summary.start} are not consolidated)", all_standalone=True)
    if alone is not None and report is not None:  # whatever a stock sentence elsewhere calls them
        return BasisStatement(frozenset(), alone, "Company does not have any subsidiaries or associates (auditors' "
                              f"report on restated standalone financial statements on page {report})",
                              all_standalone=True)
    none = next(((n, m) for n, t in texts if (m := _HAS_NONE_AT_ALL.search(t))), None)
    # Both must be seen: the sentence, and the statements themselves carrying a title without the word.
    if none is not None and any(_STATEMENT_TITLE.search(t) for _, t in texts) \
            and not any(_CONSOLIDATED_TITLE.search(t) or _OF_THE_GROUP.search(t) for _, t in texts):
        return BasisStatement(frozenset(), none[0], f"{' '.join(none[1].group(0).split())} (no statement in the "
                              "document is titled consolidated)"[:300], all_standalone=True)
    if any(_ANY_CONSOLIDATED.search(t) for _, t in texts):
        return None
    for number, text in texts:
        if m := _NONE_AT_REPORTING_DATE.search(text):
            return BasisStatement(frozenset(), number, m.group(0).strip()[:300], all_standalone=True)
    stated = next((n for n, t in texts if _STANDALONE_STATED.search(t)), None)
    for number, text in texts:
        # With neither a subsidiary nor a joint venture there is nothing to consolidate, so the
        # statements are the company's own even when the word "standalone" is not printed.
        m = _NO_SUBSIDIARY.search(text)
        if m and (stated is not None or _NO_ASSOCIATE.search(text)
                  or re.search(r"joint ventures?|associates?", m.group(0), re.I)):
            quote = m.group(0).strip() + (f" (standalone statements stated on page {stated})" if stated else "")
            return BasisStatement(frozenset(), number, quote[:300], all_standalone=True)
    for number, text in texts:
        if m := _FROM_STANDALONE.search(text):
            return BasisStatement(frozenset(), number, m.group(0).strip()[:300], all_standalone=True)
    return None
