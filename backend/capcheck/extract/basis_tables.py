"""Tables in "Basis for Offer Price" that the statement reader cannot parse.

Three shapes:
  * the peer comparison table: one row per listed peer, the name wrapped over several lines,
    columns headed by words rather than periods (revenue, face value, closing price, P/E,
    EPS basic and diluted, RoNW, NAV per share);
  * date-row tables (EPS, RoNW, NAV): the date in the first column names the period, and a
    "Weighted Average" row closes the table;
  * the issuer's own row in the peer table, which re-prints figures found elsewhere in the
    RHP (revenue, face value, EPS, RoNW, NAV), so it is a second location for them.

Every number becomes a Candidate with its page and box and goes through the usual
verification. Peer names become fields of their own (unit "text"), confirmed when the same
name is printed again elsewhere in the chapter. Peer arithmetic the RHP states (P/E = closing
price / diluted EPS; the peer average, highest and lowest P/E) is a check that confirms
single-location values or flags them. Nothing is inferred: a cell printed "NA" stays blank.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

from capcheck.domain.numbers import NumberParseError, Unit, detect_unit
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.candidates import Candidate, FieldSpec, _candidate_id
from capcheck.extract.ratio_rows import read_ratio_rows
from capcheck.extract.verify import FieldResult, _record, comparable
from capcheck.pdf.model import BBox, Page, Word
from capcheck.pdf.sections import SectionMap
from capcheck.pdf.tables import _numeric, group_rows

SECTION = "BASIS FOR OFFER PRICE"
# Peer table columns: key, header words that name the column, unit kind of the values.
PEER_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("revenue", r"revenue|turnover|total income|sales", "money"),
    ("face_value", r"face", "rupee"),
    # P/E before price: "Price / earnings ratio" names the multiple, not the share price.
    ("pe", r"p\s*/\s*e\b|\bpe\b|price\s*/\s*earnings?|price to earnings?", "multiple"),
    ("price", r"closing|price|cmp", "rupee"),
    ("eps_basic", r"basic", "rupee"),
    ("eps_diluted", r"diluted", "rupee"),
    ("ronw", r"ronw|return on net worth|roe", "percent"),
    ("nav", r"nav|net asset", "rupee"),
)
PEER_UNITS = {key: kind for key, _, kind in PEER_COLUMNS}
# The issuer's row re-prints these fields; the period is the financial year the table cites.
ISSUER_FIELDS = {"revenue": "revenue_from_operations", "face_value": "face_value", "eps_basic": "eps_basic",
                 "eps_diluted": "eps_diluted", "ronw": "ronw_reported", "nav": "nav_per_share"}
# Date-row tables: header words -> field written per period (and under "Weighted Average").
DATE_COLUMNS: tuple[tuple[str, str, Unit], ...] = (
    ("eps_basic", r"basic", Unit.RUPEE),
    ("eps_diluted", r"diluted", Unit.RUPEE),
    ("ronw_reported", r"ronw|return on net worth", Unit.PERCENT),
    ("nav_per_share", r"amount|nav|net asset", Unit.RUPEE),
)
WEIGHTED = {"eps_basic": "weighted_average_eps_basic", "eps_diluted": "weighted_average_eps_diluted",
            "ronw_reported": "weighted_average_ronw"}

_HEADER_KEYS = ("revenue", "sales", "face", "closing", "cmp", "p/e", "pe ratio", "eps", "ronw", "nav")
_NA = {"na", "n.a.", "n.a", "nil", "-", "–", "—", "n/a"}
_UNIT_HEADING = re.compile(r"^\(?\s*(?:in\s+)?(?:₹|rs\.?|inr|%)\s*\)?\s*[#*^$]*$", re.I)  # only a unit
_GAP = 8.0  # points between header words that belong to different columns
_REACH = 6.0  # a token may sit this far outside its column's header span
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
_DATE_ROW = re.compile(r"^(?:\(?[a-h]\) )?"
                       r"(?:net asset value(?: \(nav\))? per (?:equity )?shares? )?(?:nav )?(?:stub )?"
                       r"(?:as (?:on|at) )?"
                       r"(?:(?:for )?(?:the )?(?:(?:two|three|six|nine|ten|\d{1,2})[- ]months?(?: period)?|period"
                       r"|quarter|(?:financial |fiscal )?year) end(?:ed|ing)(?: on)?,? )?"
                       r"(?P<month>[A-Za-z]+) (?P<day>\d{1,2})(?:, ?| )(?P<year>\d{4})\b", re.I)
# "Fiscal 2026", "Financial Year 2026", "FY 2026": a year ending 31 March.
_FISCAL_ROW = re.compile(r"^(?:as (?:on|at) |for )?(?:fiscal(?: year)?|financial year|fy)\s*(?:ended\s+)?"
                         r"(?:march 31,?\s*)?(?P<year>\d{4})\b", re.I)
_WEIGHTED_ROW = re.compile(r"^weight(?:ed|age) average\b(?! (?:cost|price|number|no\b))", re.I)
# A bare year ("2024 27.98 1") is a row only under a column headed "Fiscal" / "Financial Year".
_BARE_YEAR_ROW = re.compile(r"^(?P<year>(?:19|20)\d{2})\b(?!\s*[-–]\s*\d)")
_FISCAL_HEADING = re.compile(r"^(?:fiscal|financial year|fy)\b(?!\s*\d)", re.I)
_END_OF_TABLE = re.compile(r"^(?:source|notes?\b|\((?:\d{1,2}|[a-z]|[ivx]{1,4})\)|\d{1,2}\.(?!\d)|[#*%^])", re.I)
_ISSUER = re.compile(r"\bour company\b|\bthe company\b|\bissuer\b", re.I)
_LISTED_PEERS = re.compile(r"^\s*(?:listed\s+)?(?:industry\s+)?peers?\b", re.I)
_ISSUER_YEAR = re.compile(r"source for our company.{0,160}?(?:financial year|fiscal(?: year)?)\s+(?:ended\s+)?"
                          r"(?:march 31,?\s+)?(?P<year>\d{4})", re.I | re.S)


@dataclass
class _Group:
    x0: float
    x1: float
    words: list[Word] = field(default_factory=list)

    @property
    def centre(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    def holds(self, w: Word, reach: float = _REACH) -> bool:
        c = (w.bbox[0] + w.bbox[2]) / 2
        return self.x0 - reach <= c <= self.x1 + reach

    def take(self, w: Word) -> None:
        self.words.append(w)
        self.x0, self.x1 = min(self.x0, w.bbox[0]), max(self.x1, w.bbox[2])


@dataclass(frozen=True)
class PeerRow:
    index: int  # 0 = the issuer's own row; peers are numbered from 1 in table order
    name: str
    basis: str | None
    name_bbox: BBox
    cells: dict[str, tuple[Word, Decimal | None]]  # column key -> printed token and value (None = NA)
    page: int
    quote: str
    is_issuer: bool


@dataclass(frozen=True)
class PeerTable:
    page: int
    rows: list[PeerRow]
    headings: dict[str, str]  # column key -> heading text as printed (carries the money unit)


@dataclass
class BasisTables:
    candidates: dict[str, list[Candidate]] = field(default_factory=dict)
    specs: list[FieldSpec] = field(default_factory=list)  # one per peer value field, for verification
    text_specs: list[FieldSpec] = field(default_factory=list)  # peer names and bases, filled by text_results
    text_results: list[FieldResult] = field(default_factory=list)  # peer names and bases
    weights: dict[tuple[str, str], Decimal] = field(default_factory=dict)  # (field, period) -> printed weight
    peers: list[PeerRow] = field(default_factory=list)
    peer_table: PeerTable | None = None

    def add(self, c: Candidate) -> None:
        self.candidates.setdefault(c.field, []).append(c)


def _cluster(words: Sequence[Word]) -> list[_Group]:
    groups: list[_Group] = []
    for w in sorted(words, key=lambda w: w.bbox[0]):
        if groups and w.bbox[0] - groups[-1].x1 <= _GAP:
            groups[-1].take(w)
        else:
            groups.append(_Group(w.bbox[0], w.bbox[2], [w]))
    return groups


def _nearest(groups: Sequence[_Group], w: Word, reach: float = 40.0) -> _Group | None:
    """The column whose heading span is nearest the token's centre (numbers are right-aligned
    under headings that are not, so a token may sit a little outside the span)."""
    c = (w.bbox[0] + w.bbox[2]) / 2
    best = min(groups, key=lambda g: max(g.x0 - c, c - g.x1, 0.0))
    return best if max(best.x0 - c, c - best.x1, 0.0) <= reach else None


def _cell(text: str) -> tuple[bool, Decimal | None]:
    """(is a table value, Decimal or None for NA). Text that is neither returns (False, None)."""
    t = text.strip().rstrip("#*^")
    if t.lower() in _NA:
        return True, None
    try:
        value = _numeric(t)
    except NumberParseError:
        return False, None
    return (False, None) if not isinstance(value, Decimal) else (True, value)


def _union(words: Sequence[Word]) -> BBox:
    return (min(w.bbox[0] for w in words), min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words), max(w.bbox[3] for w in words))


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# --- the peer comparison table ------------------------------------------------------------


_SERIAL_HEADING = re.compile(r"^(?:s|sr|sl|serial)\b\.?\s*(?:n(?:o|umber)?\b\.?)?$|^no\.?$|^#$", re.I)


_SERIAL = re.compile(r"^(?:\d{1,3}|[A-Za-z]{1,2})[.)]{0,2}$")


def _is_peer_header(text: str) -> bool:
    return bool(re.search(r"name|compan(?:y|ies)|^particulars\b", text)) and sum(k in text for k in _HEADER_KEYS) >= 4


def _peer_header_line(lines: Sequence[list[Word]]) -> int | None:
    found = _peer_header(lines)
    return found[0] if found else None


def _peer_header(lines: Sequence[list[Word]]) -> tuple[int, int] | None:
    """(first line, number of lines) of the peer table's heading. Most RHPs print it on one line;
    some centre each heading vertically, so the name and the other headings sit on lines up to
    four apart. A line holding figures ends the heading."""
    for i, line in enumerate(lines):
        if _is_peer_header(" ".join(w.text for w in line).lower()):
            return i, 1
    for i in range(len(lines)):
        for span in (2, 3, 4, 5):
            window = lines[i:i + span]
            if len(window) < span or any(sum(bool(_cell(w.text)[0]) for w in ln) >= 3 for ln in window):
                break
            if _is_peer_header(" ".join(w.text for ln in window for w in ln).lower()) \
                    and _is_peer_header_start(window[0]):
                return i, span
    return None


def _is_peer_header_start(line: list[Word]) -> bool:
    text = " ".join(w.text for w in line).lower()
    return any(k in text for k in _HEADER_KEYS) or bool(re.search(r"name|compan", text))


def _column_kinds(groups: Sequence[_Group]) -> dict[int, str]:
    """Group index -> column key. The first group is the name; a group naming the basis is
    the basis; the rest are matched to PEER_COLUMNS in order, each key used once."""
    kinds: dict[int, str] = {0: "name"}
    used: set[str] = set()
    for i, g in enumerate(groups[1:], start=1):
        text = g.text.lower()
        # Narrow columns wrap headings mid-word ("(Basi" / "c)", "Retur" / "n on Net Worth"):
        # match the heading with its spaces removed as well.
        compact = re.sub(r"\s+", "", text)
        if re.search(r"standalone|consolidated", text):
            kinds[i] = "basis"
            continue
        for key, pattern, _ in PEER_COLUMNS:
            if key not in used and (re.search(pattern, text) or re.search(pattern.replace(" ", ""), compact)):
                kinds[i], used = key, used | {key}
                break
    return kinds


def _split_eps_group(groups: list[_Group], lines: Sequence[list[Word]]) -> None:
    """One "EPS" heading over two sub-columns, "Basic" and "Diluted", printed on a line below:
    replace the EPS group with one group per sub-heading so each column keeps its own values."""
    sub = {}
    for line in lines:
        for w in line:
            t = w.text.strip("(),").lower()
            if t in ("basic", "diluted") and t not in sub:
                sub[t] = w
    if len(sub) < 2:
        return
    for i, g in enumerate(groups):
        text = g.text.lower()
        if re.search(r"\beps\b|earnings per", text) and not re.search(r"basic|diluted", text):
            del groups[i]
            for t in ("basic", "diluted"):
                w = sub[t]
                groups.append(_Group(w.bbox[0], w.bbox[2], [w]))  # the heading reads "Basic" / "Diluted"
            groups.sort(key=lambda x: x.x0)
            return


def read_peer_table(page: Page, first_page: bool = True) -> PeerTable | None:
    lines = group_rows(page.words)
    found = _peer_header(lines)
    if found is None:
        return None
    start, span = found
    groups = _cluster([w for line in lines[start:start + span] for w in line])
    if len(groups) > 4 and _SERIAL_HEADING.match(groups[0].text) and re.search(r"name|compan", groups[1].text, re.I):
        # "S. No. | Name of the Company | ...": the serial numbers are not names, so the column is
        # left out and the table starts at the names.
        edge = groups[1].x0 - 2
        top = lines[start][0].bbox[1] - 1
        lines = group_rows([w for w in page.words if w.bbox[1] < top or w.bbox[2] > edge 
                            or not _SERIAL.match(w.text)])
        groups = groups[1:]
        start = next(i for i, ln in enumerate(lines) if ln[0].bbox[1] >= top)
    if len(groups) < 4:
        return None
    name_group = groups[0]

    def figures(line: list[Word]) -> int:
        return sum(1 for w in line if not name_group.holds(w) and bool(_cell(w.text)[0]))

    def is_data_row(line: list[Word]) -> bool:
        # A row's figures, usually with its name. Some tables centre each row vertically, so the
        # figures sit on a line of their own between the lines of the name (see centred_name).
        return figures(line) >= 3 and (any(name_group.holds(w) for w in line) or centred_row(line))

    def centred_row(line: list[Word]) -> bool:
        k = lines.index(line)
        near = [ln for ln in lines[max(0, k - 1):k + 2] if ln is not line
                and abs(ln[0].bbox[1] - line[0].bbox[1]) <= 8 and all(name_group.holds(w) for w in ln)]
        return figures(line) >= 4 and bool(near)

    def centred_name(k: int) -> bool:
        """A name line just above a row whose figures have no name beside them."""
        if k + 1 >= len(lines) or not all(name_group.holds(w) for w in lines[k]):
            return False
        nxt = lines[k + 1]
        return is_data_row(nxt) and not any(name_group.holds(w) for w in nxt) \
            and nxt[0].bbox[1] - lines[k][0].bbox[1] <= 8

    # A short heading ("Companies") centred over long, left-aligned names: when the rows start
    # left of the heading, the name column runs from the rows' left edge to the next column.
    below = lines[start + span:start + span + 12]
    if len(groups) > 1:
        def has_figures(ln: list[Word]) -> bool:
            return sum(bool(_cell(w.text)[0]) for w in ln) >= 3

        def beside_figures(ln: list[Word]) -> bool:  # a name line just above or below its row's figures
            return all(w.bbox[2] < groups[1].x0 for w in ln) and any(
                has_figures(o) and abs(o[0].bbox[1] - ln[0].bbox[1]) <= 8 for o in below)

        rows_left = [ln for ln in below if (has_figures(ln) or beside_figures(ln))
                     and ln[0].bbox[2] < groups[1].x0 and ln[0].bbox[0] < name_group.x0 - _REACH]
        # A long name runs on to the right of the short heading over it.
        rows_right = [w for ln in below if has_figures(ln) and name_group.holds(ln[0]) for w in ln
                      if name_group.x1 + _REACH < w.bbox[2] < groups[1].x0 and not _cell(w.text)[0]]
        if rows_right:
            name_group.x1 = groups[1].x0 - _REACH
        if rows_left:
            name_group.x0 = min(name_group.x0, min(ln[0].bbox[0] for ln in rows_left))
            name_group.x1 = max(name_group.x1, groups[1].x0 - _GAP)

    # Header words on the lines below the header line, up to the first data row.
    i = start + span
    end = i
    while end < len(lines) and not is_data_row(lines[end]) and not centred_name(end):
        end += 1
    _split_eps_group(groups, lines[start + span:end])
    while i < end:
        for w in lines[i]:
            g = _nearest(groups, w)
            if g is not None:
                g.take(w)
        i += 1
    kinds = _column_kinds(groups)
    # A peer table states P/E with what it is worked from: diluted EPS, or the market price.
    if "pe" not in kinds.values() or not {"eps_diluted", "price"} & set(kinds.values()):
        return None

    rows: list[PeerRow] = []
    current: dict | None = None
    listed_heading_seen = False
    group_basis: str | None = None  # from a sub-heading such as "Listed peer (Consolidated basis)"

    def close() -> None:
        if current is None:
            return
        name = _NOTE_MARKS.sub("", " ".join(w.text for w in current["name"]))
        cells: dict[str, tuple[Word, Decimal | None]] = {}
        for w in current["values"]:
            g = _nearest(groups, w)
            if g is None:
                continue
            kind = kinds.get(groups.index(g))
            if kind in (None, "name", "basis") or kind in cells:
                continue
            if w.text.endswith("%") and kind != "ronw":
                continue  # a percentage beside a blank P/E is the RoNW of the next column
            is_value, value = _cell(w.text)
            if is_value:
                cells[kind] = (w, value)
        basis = " ".join(w.text for w in current["basis"]) or current["group_basis"]
        quote = " ".join(w.text for w in current["all"])[:500]
        # The issuer's row says "Our Company", or comes before a "Listed peers" sub-heading, or
        # (named, unlisted) leads the table with no market price and no P/E.
        unlisted_first = first_page and not rows and cells.get("price", (None, None))[1] is None and \
            cells.get("pe", (None, None))[1] is None and listed_heading_seen is False
        rows.append(PeerRow(0, name, basis, _union(current["name"]), cells, page.number, quote,
                            bool(_ISSUER.search(name)) or current["before_listed"] or unlisted_first))

    # Name lines that belong to the next row: the lines just above a row whose figures sit on a
    # line with no name, when that row is nearer than the row above.
    data_y = [ln[0].bbox[1] for ln in lines[i:] if is_data_row(ln)]
    to_next: set[int] = set()
    for k in range(i, len(lines)):
        ln = lines[k]
        if is_data_row(ln) or not all(name_group.holds(w) for w in ln):
            continue
        if _LISTED_PEERS.search(" ".join(w.text for w in ln)):
            continue  # a sub-heading, never part of a name
        y = ln[0].bbox[1]
        nxt = next((j for j in range(k + 1, len(lines)) if is_data_row(lines[j])), None)
        if nxt is None:
            continue
        if any(name_group.holds(w) for w in lines[nxt]):
            # The figures stand beside a line of the name. The widest gap between the last row and
            # this one, when there is one, is where its name starts: "Ahluwalia Contracts" above
            # "India Ltd  2  543.65 ..." is not the end of the peer before it.
            last = max((j for j in range(i, k) if is_data_row(lines[j])), default=None)
            if last is None:
                continue
            if any(_LISTED_PEERS.search(" ".join(w.text for w in lines[j])) for j in range(last + 1, k)):
                to_next.add(k)  # the first peer's name, below the "Industry peers" sub-heading
                continue
            tops = [lines[j][0].bbox[1] for j in range(last, nxt + 1)]
            gaps = [b - a for a, b in zip(tops, tops[1:], strict=False)]
            widest = max(range(len(gaps)), key=lambda g: gaps[g])
            others = [g for n, g in enumerate(gaps) if n != widest]
            if others and gaps[widest] > max(others) + 2 and k > last + widest:
                to_next.add(k)
            continue
        prev_y = max((d for d in data_y if d < y), default=None)
        if prev_y is None or lines[nxt][0].bbox[1] - y < y - prev_y:
            to_next.add(k)
    carried: list[Word] = []  # name words waiting for the row below

    while i < len(lines):
        line = lines[i]
        text = " ".join(w.text for w in line)
        if (line[0].bbox[0] < name_group.x0 - 6 and not _LISTED_PEERS.match(text)) or _END_OF_TABLE.match(text):
            break
        if i in to_next:
            carried += line
            i += 1
            continue
        if not is_data_row(line) and _LISTED_PEERS.search(text) and not any(_cell(w.text)[1] for w in line):
            # A sub-heading between the issuer and the listed peers: note it and read on.
            if current is not None:
                current["before_listed"] = not listed_heading_seen
            listed_heading_seen = True
            m = re.search(r"standalone|consolidated", text, re.I)
            group_basis = m.group(0).title() if m else group_basis
            i += 1
            continue
        if is_data_row(line):
            close()
            current = {"name": list(carried), "basis": [], "values": [], "all": carried + list(line),
                       "group_basis": group_basis, "before_listed": False}
            carried = []
            for w in line:
                g = _nearest(groups, w)
                kind = kinds.get(groups.index(g)) if g is not None else None
                if kind == "name":
                    current["name"].append(w)
                elif kind == "basis":
                    current["basis"].append(w)
                elif kind is not None:
                    current["values"].append(w)
        elif current is not None and all(name_group.holds(w) or (groups[1].holds(w) if len(groups) > 1 else False)
                                         for w in line):
            for w in line:  # the name (rarely the basis) wrapped onto another line
                (current["name"] if name_group.holds(w) else current["basis"]).append(w)
            current["all"] += line
        else:
            break
        i += 1
    close()
    if not rows:
        return None
    n = 0
    out = []
    for r in rows:
        if r.is_issuer:
            out.append(r)
        else:
            n += 1
            out.append(PeerRow(n, r.name, r.basis, r.name_bbox, r.cells, r.page, r.quote, False))
    headings = {kind: groups[gi].text for gi, kind in kinds.items()}
    return PeerTable(page.number, out, headings)


def _peer_unit(kind: str, groups_text: str) -> Unit | None:
    unit_kind = PEER_UNITS[kind]
    if unit_kind == "money":
        return detect_unit(groups_text)  # from the column heading, e.g. "(₹ in million)"; never assumed
    return {"rupee": Unit.RUPEE, "multiple": Unit.MULTIPLE, "percent": Unit.PERCENT}[unit_kind]


def peer_specs(n: int) -> list[FieldSpec]:
    specs = []
    for i in range(1, n + 1):
        for key, _, kind in PEER_COLUMNS:
            specs.append(FieldSpec(id=f"peer_{i:02d}_{key}", kind="basis", unit=kind, criticality="non_critical",
                                   sections=(SECTION,)))
    return specs


# --- date-row tables (EPS, RoNW, NAV) --------------------------------------------------------


def _period(month: str, year: str) -> str | None:
    name = month.lower()
    idx = next((i for i, m in enumerate(_MONTHS, start=1) if m.startswith(name[:3]) and len(name) >= 3), None)
    if idx is None:
        return None
    return f"FY{int(year) % 100:02d}" if idx == 3 else f"{_MONTHS[idx - 1][:3].title()}-{year}"


_DAY_FIRST = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)? ([A-Z][a-z]{2,8}),? (\d{4})\b")  # "31st March, 2026"


def _date_rows(page: Page) -> list[tuple[int, str | None, bool, list[Word]]]:
    """(line index, period or None for a weighted-average row, is_weighted, value words)."""
    out = []
    fiscal_column = False  # the table above is headed "Fiscal": its rows are bare years
    for i, line in enumerate(group_rows(page.words)):
        # The three words keep their places, so the figures after them are still found by position.
        text = _DAY_FIRST.sub(r"\2 \1, \3", " ".join(w.text for w in line))
        if _FISCAL_HEADING.match(text) and not _DATE_ROW.match(text):
            fiscal_column = True
            continue
        bare = _BARE_YEAR_ROW.match(text) if fiscal_column else None
        if bare and len(line) >= 2:
            out.append((i, f"FY{int(bare.group('year')) % 100:02d}", False, line[1:]))
            continue
        m = _DATE_ROW.match(text) or _FISCAL_ROW.match(text)
        if not m and not _WEIGHTED_ROW.match(text):
            fiscal_column = False
        if m:
            period = (_period(m.group("month"), m.group("year")) if "month" in m.groupdict()
                      else f"FY{int(m.group('year')) % 100:02d}")
            rest = text[m.end():].strip()
            if period is None or _DATE_ROW.search(rest) or _FISCAL_ROW.match(rest):
                continue  # a header made of dates (one per column), not a date-labelled row
            n_label = len(m.group(0).split())
            out.append((i, period, False, line[n_label:]))
        elif _WEIGHTED_ROW.match(text):
            words = line[2:]
            # "Weighted Average (of the above three years) 6.92": the figures follow the bracket
            if words and words[0].text.startswith("(") and not _cell(words[0].text)[0]:
                end = next((k for k, w in enumerate(words) if w.text.endswith(")")), None)
                words = words[end + 1:] if end is not None else words
            out.append((i, None, True, words))
    return out


def _cell_label(heading: str, row: str) -> str:
    """What a table cell means, for a person or the AI label check: its column heading and its
    row. In these tables the heading says what the figure is (for example "Diluted EPS") and the
    row says whose or which date, so the row alone would read as a date or a company name."""
    heading, row = " ".join(heading.split()), " ".join(row.split())
    return (f"{heading} (row: {row})" if heading else row)[:160]


_BONUS_HALVES = re.compile(r"\bpre[- ]?(?:bonus|split)\b.*\bpost[- ]?(?:bonus|split)\b", re.I)


def _after_the_bonus(lines: list[list[Word]], first: int, rows: set[int]) -> float | None:
    """Where the "Post-Bonus" half of a table begins, when its heading has a "Pre-Bonus" half before it."""
    for j in range(first - 1, max(-1, first - 5), -1):
        if j in rows:
            return None
        if _BONUS_HALVES.search(" ".join(w.text for w in lines[j])):
            pre = next(k for k, w in enumerate(lines[j]) if w.text.lower().startswith("pre"))
            post = next(k for k, w in enumerate(lines[j]) if k > pre and w.text.lower().startswith("post"))
            # the halves are centred over their columns: the border lies midway between the two names
            return (lines[j][pre].bbox[2] + lines[j][post].bbox[0]) / 2
    return None


def read_date_tables(page: Page) -> tuple[list[Candidate], dict[tuple[str, str], Decimal]]:
    """Candidates from the date-row tables, and the weight printed against each period (used to
    recompute the weighted averages)."""
    lines = group_rows(page.words)
    rows = _date_rows(page)
    if not rows:
        return [], {}
    cands: list[Candidate] = []
    weights: dict[tuple[str, str], Decimal] = {}
    # Split into tables: consecutive rows; a weighted-average row closes a table.
    tables: list[list[tuple[int, str | None, bool, list[Word]]]] = []
    for row in rows:
        if tables and row[0] <= tables[-1][-1][0] + 2 and not tables[-1][-1][2]:
            tables[-1].append(row)
        else:
            tables.append([row])
    row_lines = {r[0] for r in rows}
    previous: tuple[int, list[_Group]] | None = None  # (last line, header) of the table above
    for table in tables:
        first = table[0][0]
        header: list[_Group] | None = None
        for j in range(first - 1, max(-1, first - 5), -1):
            if j in row_lines:
                break  # another table row ("Weighted Average 5.06") is not a heading
            text = " ".join(w.text for w in lines[j]).lower()
            if any(re.search(p, text) for _, p, _ in DATE_COLUMNS) or "weight" in text:
                header = _cluster(lines[j])
                if j > 0 and re.search(r"\beps\b", text) and not re.search(r"basic|diluted", text) \
                        and j - 1 not in row_lines and len(lines[j - 1]) <= 8:
                    # The heading wraps: "Basic & Diluted" above "EPS (in ₹)"; the line above belongs
                    # to the column it stands over.
                    for w in lines[j - 1]:
                        over = next((g for g in header if w.bbox[0] < g.x1 and w.bbox[2] > g.x0), None)
                        if over is not None and 0 < lines[j][0].bbox[1] - w.bbox[1] <= 18:
                            over.take(w)
                break
        if header is None and previous is not None and first <= previous[0] + 2:
            header = previous[1]  # rows after a mid-table weighted-average row keep the table's heading
        if header is None:
            continue
        previous = (table[-1][0], header)
        if (edge := _after_the_bonus(lines, first, row_lines)) is not None:
            # Two halves, before and after a bonus issue: only the second is in today's shares.
            header = [header[0], *(g for g in header[1:] if g.x1 > edge)]
            table = [(li, p, w, [x for x in words if x.bbox[2] > edge]) for li, p, w, words in table]
        kinds: dict[int, list[tuple[str, Unit]]] = {}
        weight_group = next((gi for gi, g in enumerate(header) if "weight" in g.text.lower()), None)
        # The heading over the date column names the table ("NAV per Equity Share"); it is not a
        # value column, so it must not take the field from the column that holds the figures.
        # Only a heading with figures beneath it is a value column: the heading over the dates
        # ("NAV per Equity Share") names the table and must not take the field from "Amount".
        def column(w: Word, words: list[Word], header: list[_Group] = header) -> _Group | None:
            g = _nearest(header, w)
            if g is None and w.bbox[0] > header[-1].x1 and sum(bool(_cell(x.text)[0]) for x in words) == 1 \
                    and (len(header) == 2 or (w.bbox[0] + w.bbox[2]) / 2 - header[-1].x1 <= 60):
                g = header[-1]  # the only figure in the row, right-aligned past the last heading
            return g

        with_values = {header.index(g) for _, _, _, words in table for w in words
                       if _cell(w.text)[0] and (g := column(w, words)) is not None} - {weight_group}
        for gi, g in enumerate(header):
            text = g.text.lower()
            if gi == weight_group:
                continue
            if with_values and gi not in with_values:
                continue
            if len(header) == 2 and gi == 1 and _UNIT_HEADING.match(text):
                text = header[0].text.lower()  # "Net Asset Value per Equity Share | In ₹": the name is on the left
            used = {k for ks in kinds.values() for k, _ in ks}
            # A "Basic and Diluted EPS" column holds both figures; otherwise the first match wins.
            both = re.search(r"basic", text) and re.search(r"diluted", text)
            for key, pattern, unit in DATE_COLUMNS:
                if re.search(pattern, text) and key not in used:
                    kinds.setdefault(gi, []).append((key, unit))
                    if not (both and key == "eps_basic"):
                        break
        if not kinds:
            continue
        # One value column beside the weights: a row with a single figure (the weighted average, a
        # stub period) can only hold that column's figure, however far from its heading it is set.
        only = next(iter(kinds)) if weight_group is not None and len(header) == 3 and len(kinds) == 1 else None
        for li, period, weighted, words in table:
            figures = [w for w in words if _cell(w.text)[0] and _cell(w.text)[1] is not None]
            quote = " ".join(w.text for w in lines[li])[:500]
            blank = any(_cell(w.text) == (True, None) for w in words)  # "NA 1": the figure is not stated
            for w in words:
                is_value, value = _cell(w.text)
                if not is_value or value is None or re.fullmatch(r"20\d\d[*#^]*", w.text):
                    continue  # no figure, or the year of a date that wraps ("June 30," over "2026")
                g = _nearest(header, w) if weight_group is not None else column(w, words)
                if only is not None and len(figures) == 1 and not blank:
                    g = header[only]
                elif only is not None and len(figures) == 2:  # both columns filled: left to right
                    left, right = sorted((only, weight_group))
                    g = header[left] if w is figures[0] else header[right]
                if g is None and weight_group == len(header) - 1 and w.bbox[0] > header[-1].x1 \
                        and re.fullmatch(r"\d", w.text.strip()):
                    g = header[-1]  # a single-digit weight printed at the far right, past its "Weight" heading
                if g is not None and header.index(g) == weight_group and period and not weighted:
                    for ks in kinds.values():
                        for key, _ in ks:
                            weights[(key, period)] = value
                    continue
                if g is None or header.index(g) not in kinds:
                    continue
                for key, unit in kinds[header.index(g)]:
                    fld = WEIGHTED.get(key) if weighted else key
                    if fld is None:
                        continue
                    cands.append(Candidate(
                        id=_candidate_id(fld, page.number, w.bbox, None if weighted else period), field=fld,
                        period=None if weighted else period, value=value, placeholder=False, unit=unit,
                        printed=w.text, page=page.number, bbox=w.bbox, quote=quote, section=SECTION,
                        # The column heading carries the meaning; the row only names the date.
                        label=_cell_label(g.text, " ".join(x.text for x in lines[li][:len(lines[li]) - len(words)]))))
    return cands, weights


# --- putting it together ---------------------------------------------------------------------


def _issuer_year(page: Page) -> str | None:
    m = _ISSUER_YEAR.search(" ".join(page.lines))
    return f"FY{int(m.group('year')) % 100:02d}" if m else None


def _elsewhere(pages: Sequence[Page]) -> list[Page]:
    """Where the chapter really stands when the contents page gives a wrong page number: the page with
    its first table (weighted average EPS) and the two after it."""
    for i, p in enumerate(pages):
        text = " ".join(p.lines)
        if re.search(r"weighted average", text, re.I) and re.search(r"\bweights?\b", text, re.I) \
                and re.search(r"1\.? (?:restated )?basic.{0,40}(?:earnings?.{0,25}per|eps)", text, re.I):
            return list(pages[i:i + 3])
    return []


# The chapter's own statement that its figures are the company's alone.
_CHAPTER_STANDALONE = re.compile(
    r"in this (?:section|chapter) (?:is|are) (?:based on|derived from) (?:our company['’]?s? |the |our )?"
    r"(?:restated )?standalone\b", re.I)
_ON_BASIS = re.compile(r"^(?:\(?[a-z0-9]{1,3}[.)] ?)?(?:on|as per|based on)? ?(?:the )?(?:restated )?"
                       r"(?P<kind>standalone|consolidated)(?: restated)?"
                       r"(?: basis| financial (?:information|statements?))?"
                       r"[:.*]*$", re.I)
# "2. Price to earnings", but not the numbered row "2. As on March 31, 2025".
_NUMBERED = re.compile(r"^\d{1,2}[.)]\s*(?!(?:as|for|march|fiscal|financial year|fy)\b)[a-z]", re.I)


def _without_standalone(pages: Sequence[Page]) -> list[Page]:
    """The chapter of a document that prints both sets, without the tables under "On Standalone Basis": the
    ones under "On Consolidated Basis" belong with the statements read. A new numbered heading ends either."""
    out, alone = [], False
    for page in pages:
        words = []
        for line in group_rows(page.words):
            text = " ".join(w.text for w in line)
            if m := _ON_BASIS.match(text):
                alone = m.group("kind").lower() == "standalone"
            elif _NUMBERED.match(text):
                alone = False
            if not alone:
                words += line
        out.append(replace(page, words=words) if len(words) < len(page.words) else page)
    return out


def read_basis_tables(pages: Sequence[Page], sections: SectionMap, *, both_sets: bool = False) -> BasisTables:
    """both_sets: the document prints consolidated and standalone statements; only the consolidated is read."""
    out = BasisTables()
    sec = sections.find(SECTION)
    if sec is None:
        return out
    chapter = [p for p in pages if sec.contains(p.number)]
    standalone_only = both_sets and any(_CHAPTER_STANDALONE.search(" ".join(p.lines)) for p in chapter[:1])
    if both_sets:
        chapter = _without_standalone(chapter)
    issuer_year: str | None = None
    last_peer_page: int | None = None
    for page in chapter:
        cands, weights = ([], {}) if standalone_only else read_date_tables(page)
        for c in cands:
            out.add(c)
        out.weights.update(weights)
        continuing = last_peer_page is not None and page.number == last_peer_page + 1
        if out.peers and not continuing:
            continue
        table = read_peer_table(page, first_page=not out.peers)
        if table is None:
            continue
        if out.peers:
            # The table runs on to this page under a repeated heading: number its peers on.
            offset = max(r.index for r in out.peers)
            rows = [PeerRow(r.index + offset, r.name, r.basis, r.name_bbox, r.cells, r.page, r.quote, False)
                    for r in table.rows if not r.is_issuer]
            out.peers = [*out.peers, *rows]
            table = PeerTable(table.page, rows, table.headings)
        else:
            out.peers, out.peer_table = table.rows, table
            issuer_year = _issuer_year(page)
        last_peer_page = page.number
        for r in table.rows:
            for key, (w, value) in r.cells.items():
                if r.is_issuer:
                    if key not in ISSUER_FIELDS or value is None:
                        continue
                    if key == "revenue" and not re.search(r"revenue", table.headings.get(key, ""), re.I):
                        continue  # a "Sales" or "Total income" column is not revenue from operations
                    period = None if key == "face_value" else issuer_year
                    if period is None and key != "face_value":
                        continue  # the table does not say which year the issuer's figures are for
                    fld = ISSUER_FIELDS[key]
                elif value is None:
                    continue  # printed NA: recorded as not stated once the field is verified (finish_basis)
                else:
                    fld, period = f"peer_{r.index:02d}_{key}", None
                unit = _peer_unit(key, table.headings.get(key, ""))
                out.add(Candidate(
                    id=_candidate_id(fld, page.number, w.bbox, period), field=fld, period=period, value=value,
                    placeholder=False, unit=unit, printed=w.text, page=page.number, bbox=w.bbox, quote=r.quote,
                    section=SECTION, label=_cell_label(table.headings.get(key, ""), r.name)))
            if r.is_issuer:
                continue
            for suffix, text in (("name", r.name), ("basis", r.basis)):
                if not text:
                    continue
                out.text_results.append(_text_result(f"peer_{r.index:02d}_{suffix}", text, r, chapter))
    # A second reader, line by line, for the dates and figures the column reader left out.
    rows = read_ratio_rows([] if standalone_only else chapter, SECTION)
    have = {(name, c.period) for name, found in out.candidates.items() for c in found}
    if not any(name in ("eps_basic", "ronw_reported", "nav_per_share") for name, _ in have) and not rows.candidates \
            and not standalone_only:
        rows = read_ratio_rows(_elsewhere(pages), SECTION)
    for c in rows.candidates:
        if (c.field, c.period) not in have:
            out.add(c)
    out.weights = {**rows.weights, **out.weights}
    n = max((r.index for r in out.peers), default=0)
    out.specs = peer_specs(n)
    out.text_specs = [FieldSpec(id=f"peer_{i:02d}_{s}", kind="basis", unit="rupee", criticality="non_critical",
                                sections=(SECTION,)) for i in range(1, n + 1) for s in ("name", "basis")]
    return out


_NOTE_MARKS = re.compile(r"[\s*#^@$]+$")  # footnote marks after a name: "Ahluwalia Contracts India Ltd**"
# A name that starts in the middle, or runs on past its legal ending into the next one.
_BROKEN_NAME = re.compile(r"^(?:&|and\b|Ltd\b|Limited\b|Sons\b)|\b(?:Limited|Ltd)\b[.*#^@\s]*\s(?!\()\w", re.I)


# A serial number or a basis on its own ("2", "(Consolidated)") is a cell read from the wrong column.
_NOT_A_NAME = re.compile(r"^[^A-Za-z]*(?:[A-Za-z]{1,2}[^A-Za-z]*)?$|^\W*(?:consolidated|standalone)\W*$", re.I)


def _text_result(fld: str, text: str, row: PeerRow, chapter: Sequence[Page]) -> FieldResult:
    """A name or basis as printed. Confirmed when the same words appear again on another page
    of the chapter (the KPI comparison and its notes repeat every peer's name)."""
    key = _key(text)
    elsewhere = sorted({p.number for p in chapter if p.number != row.page and key in _key(" ".join(p.lines))})
    src = Candidate(id=_candidate_id(fld, row.page, row.name_bbox, None), field=fld, period=None, value=None,
                    placeholder=False, unit=Unit.TEXT, printed=text, page=row.page, bbox=row.name_bbox,
                    quote=row.quote, section=SECTION, label=text)
    if fld.endswith("_name") and _BROKEN_NAME.search(text):
        return FieldResult(fld, None, text, Unit.TEXT, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW, [src],  # type: ignore[arg-type]
                           ["anchor"], ["name: reads like parts of two names; a person checks it"])
    if fld.endswith("_name") and _NOT_A_NAME.match(text):
        return FieldResult(fld, None, text, Unit.TEXT, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW, [src],  # type: ignore[arg-type]
                           ["anchor"], ["name: not a company name; a person checks it"])
    if elsewhere:
        return FieldResult(fld, None, text, Unit.TEXT, Confidence.GREEN, ValidationStatus.VERIFIED, [src],  # type: ignore[arg-type]
                           ["anchor", f"agreement: also printed on page{'s' if len(elsewhere) > 1 else ''} "
                                      f"{', '.join(map(str, elsewhere))}"], [])
    return FieldResult(fld, None, text, Unit.TEXT, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW, [src],  # type: ignore[arg-type]
                       ["anchor"], ["agreement: single location only"])


# --- checks over the verified values -------------------------------------------------------------


def _value(results: dict, fld: str, period: str | None = None) -> tuple[Decimal, Unit | None] | None:
    r = results.get((fld, period))
    if r is None or r.value is None or r.confidence is Confidence.RED or isinstance(r.value, str):
        return None
    return r.value, r.unit


def _places(value: Decimal) -> int:
    exp = value.as_tuple().exponent
    return max(0, -exp) if isinstance(exp, int) else 2


def finish_basis(results: list[FieldResult], tables: BasisTables) -> None:
    """Arithmetic the RHP states, recomputed: P/E = closing price / diluted EPS for each peer;
    the peer average, highest and lowest P/E; the issuer's NAV = total equity / shares; and
    RoNW in the Basis chapter against ROE in the KPI table (the same ratio, printed twice)."""
    by = {r.key: r for r in results}
    peers = tables.peers
    for p in peers:  # cells printed NA: the field exists, is blank, and says why
        if p.is_issuer:
            continue
        for key, (w, value) in p.cells.items():
            r = by.get((f"peer_{p.index:02d}_{key}", None))
            if value is None and r is not None and r.value is None:
                r.status, r.checks_failed = ValidationStatus.MISSING, []
                r.checks_passed = ["anchor", "round_trip"]
                r.note = f"printed as {w.text}: not stated for this peer"
                r.sources = [Candidate(id=_candidate_id(r.field, p.page, w.bbox, None), field=r.field, period=None,
                                       value=None, placeholder=True, unit=None, printed=w.text, page=p.page,
                                       bbox=w.bbox, quote=p.quote, section=SECTION, label=p.name)]
    pe_fields = []
    for p in peers:
        if p.is_issuer:
            continue
        pe, price, eps = (f"peer_{p.index:02d}_{k}" for k in ("pe", "price", "eps_diluted"))
        pe_fields.append(pe)
        stated, pr, ep = _value(by, pe), _value(by, price), _value(by, eps)
        if stated is None or pr is None or ep is None or ep[0] <= 0:
            continue
        q = Decimal(1).scaleb(-_places(stated[0]))
        computed = (pr[0] / ep[0]).quantize(q)
        _record(by, [pe, price, eps], None, f"peer P/E = closing price / diluted EPS ({p.name})",
                abs(computed - stated[0]) <= q, f"computed {computed} vs stated {stated[0]}")
    # A peer whose P/E the RHP prints as NA (a loss) is not in its average, highest or lowest.
    stated_na = {f for f in pe_fields if (r := by.get((f, None))) is not None and r.value is None
                 and r.status is ValidationStatus.MISSING and (r.note or "").startswith("printed as")}
    pe_fields = [f for f in pe_fields if f not in stated_na]
    pes = [_value(by, f) for f in pe_fields]
    if pes and all(v is not None for v in pes):
        values = [v[0] for v in pes if v is not None]
        for fld, name, fn in (("peer_average_pe", "peer average P/E = arithmetic mean of the peers' P/E",
                               lambda xs: sum(xs) / len(xs)),
                              ("peer_pe_highest", "highest peer P/E = the largest P/E in the peer table", max),
                              ("peer_pe_lowest", "lowest peer P/E = the smallest P/E in the peer table", min)):
            stated = _value(by, fld)
            if stated is None:
                continue
            q = Decimal(1).scaleb(-_places(stated[0]))
            computed = Decimal(fn(values)).quantize(q)
            ok = abs(computed - stated[0]) <= q
            # Each P/E proved on its own (price / EPS) is read rightly: then the RHP's stated average
            # does not follow from its own table, and only that figure needs a person.
            proved = all(by[(f, None)].confidence is Confidence.GREEN for f in pe_fields)
            _record(by, [fld] if proved and not ok else [fld, *pe_fields], None, name, ok,
                    f"computed {computed} vs stated {stated[0]}")
    for key, target in WEIGHTED.items():  # weighted average = sum(value x weight) / sum(weights)
        stated = _value(by, target)
        periods = [p for (f, p) in tables.weights if f == key]
        if stated is None or not periods:
            continue
        terms = [(_value(by, key, p), tables.weights[(key, p)]) for p in periods]
        if any(v is None for v, _ in terms):
            continue
        total = sum(w for _, w in terms)
        if total <= 0:
            continue
        q = Decimal(1).scaleb(-_places(stated[0]))
        computed = (sum(v[0] * w for v, w in terms if v is not None) / total).quantize(q, rounding=ROUND_HALF_UP)
        _record(by, [target, *(key for _ in periods)], None,
                f"{target.replace('_', ' ')} = sum of each year's value x its weight / sum of the weights",
                abs(computed - stated[0]) <= q, f"computed {computed} vs stated {stated[0]}")
    shares = _value(by, "issued_capital_shares")
    for fld, period in list(by):
        if fld != "nav_per_share" or period is None or shares is None:
            continue
        nav, equity = _value(by, fld, period), _value(by, "total_equity", period)
        if nav is None or equity is None or equity[1] is None or shares[0] <= 0:
            continue
        q = Decimal(1).scaleb(-_places(nav[0]))
        computed = (comparable(equity[0], equity[1]) / shares[0]).quantize(q)
        ok = abs(computed - nav[0]) <= q
        # A match confirms all three figures. A mismatch flags the stated NAV only: RHPs define NAV
        # on net worth or on a weighted share count as well, so it does not show that the balance
        # sheet's total equity (checked by its own identities) is wrong.
        _record(by, [fld, "total_equity", "issued_capital_shares"] if ok else [fld], period,
                "NAV per share = total equity / shares outstanding", ok, f"computed {computed} vs stated {nav[0]}")
    for fld, period in list(by):
        if fld != "ronw_reported" or period is None:
            continue
        a, b = _value(by, fld, period), _value(by, "roe_reported", period)
        if a is None or b is None:
            continue
        if a[0] != b[0]:
            # RHPs define the two differently (closing against average net worth, with or without
            # minority interest): a difference says nothing about a misread. Each figure is checked
            # on its own (the weighted average, a second printing).
            continue
        _record(by, [fld, "roe_reported"], period,
                "RoNW (Basis for Offer Price) = ROE (KPI table): PAT / average net worth, printed twice",
                True, f"{a[0]} vs {b[0]}")

