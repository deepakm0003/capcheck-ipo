"""Reads label-and-number tables (financial statements, KPI tables) from word positions.

Numbers in RHP tables are right-aligned under period headers, so columns are found by
clustering the right edges of numeric tokens, and each column is given a period from the
nearest year and month words in the header above it. Nothing is guessed: a column whose
period cannot be read is labelled None and its values are flagged downstream.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal

from capcheck.domain.numbers import NumberParseError, Unit, detect_unit, parse_number
from capcheck.pdf.model import BBox, Page, Word

PLACEHOLDER = "[●]"  # value not yet fixed when the RHP was filed (e.g. price band)
_PLACEHOLDER_TOKENS = {"[●]", "[•]", "[ ● ]", "●", "•"}
_DASHES = {"-", "–", "—", "Nil", "nil", "NIL"}
_YEAR = re.compile(r"^(?:FY|FISCAL)?(?:19|20)\d{2}[#*,.]*$", re.I)  # "2026", "FY2026"
_DAY_YEAR = re.compile(r"^\d{1,2},((?:19|20)\d{2})[#*^,]*$")  # "March 31,2026", set without the space
_FY_SHORT = re.compile(r"^FY(\d{2})[#*,.]*$", re.I)  # "FY26"
# "31-03-2026", "31.03.2026": a year end written as a date (many SME prospectuses).
_DATE = re.compile(r"^\d{1,2}[-./](\d{1,2})[-./]((?:19|20)\d{2})[#*^,]*$")
# The same with a two-digit year, "30-09-26": day and month must then have two digits each.
_DATE_SHORT = re.compile(r"^(?:0[1-9]|[12]\d|3[01])[-./](0[1-9]|1[0-2])[-./]([12]\d|3[0-5])[#*^,]*$")
# "Fiscal 2026", "FY 2026", "Financial Year 2026": a year to March 31 with no month printed.
_FISCAL_WORDS = {"fiscal", "fiscals", "fy", "f.y.", "f.y"}
_MONTHS = {m: i for i, m in enumerate(
    ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
     "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"], start=1)}
_SHORT_MONTHS = {**{m[:3]: i for m, i in _MONTHS.items()}, "SEPT": 9}  # "30 Sept 2024"
_DAY_ONLY = re.compile(r"^(?:[1-9]|[12]\d|3[01])$")
_ROW_TOLERANCE = 3.0  # points: words whose vertical centres are this close share a row
# "May-2026", "31-March-2026"
_MONTH_YEAR = re.compile(r"^(?:\d{1,2}[-/])?([A-Za-z]{3,9})[-/'’]((?:19|20)\d{2}|\d{2})[#*^,]*$")  # and "31/Mar/25"
_DAY_MONTH = re.compile(r"^\d{1,2}-([A-Za-z]{3,9})-$")  # "31-March-" set over "2026"
_COLUMN_TOLERANCE = 12.0  # points: right edges this close belong to one column


@dataclass(frozen=True)
class Cell:
    text: str  # exactly as printed
    value: object  # Decimal, None for a dash, or PLACEHOLDER
    bbox: BBox
    column: int


@dataclass
class Row:
    label: str
    label_bbox: BBox | None
    cells: list[Cell]
    y: float
    words: list[Word] = field(default_factory=list)
    unit: Unit | None = None  # unit stated in the row itself (KPI tables), overrides the caption
    # The heading the row sits under: "non-current" / "current" (liabilities), or "eps" for the
    # bare "Basic (₹)" / "Diluted (₹)" rows under "Earnings per equity share".
    context: str | None = None
    # Columns in which this side of the statement adds up to its printed total (_mark_footing).
    foots: frozenset[int] = frozenset()

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass(frozen=True)
class Column:
    right: float
    period: str | None  # "FY26" for a March year end, "Jun-2026" for a stub period
    is_stub: bool


@dataclass
class Table:
    page: int  # 1-based physical page
    unit: Unit | None
    unit_caption: str | None
    columns: list[Column]
    rows: list[Row]
    company_columns: bool = False  # columns are companies (a peer comparison), never periods
    above: Table | None = None  # figures printed on the page above this table, under no heading of their own
    before: Table | None = None  # the same, read as the end of the statement on the page before

    def find_rows(self, label_pattern: re.Pattern[str]) -> list[Row]:
        return [r for r in self.rows if label_pattern.search(r.label)]


def _numeric(text: str) -> object:
    """Decimal, PLACEHOLDER, or raises NumberParseError. A dash or "Nil" in a financial
    statement means a nil amount, so it reads as 0 (the citation still shows the dash)."""
    if text.endswith(".") and not text.endswith(".."):
        raise NumberParseError("sentence text, not a table value")
    if _DAY_YEAR.match(text):
        raise NumberParseError("the end of a date, not a table value")
    t = text.strip().rstrip("#*^")
    if t in _PLACEHOLDER_TOKENS or t.replace(" ", "") in _PLACEHOLDER_TOKENS:
        return PLACEHOLDER
    if t in _DASHES:
        return Decimal(0)
    if t.startswith("(") and t.endswith("%)"):
        t = f"({t[1:-2]})"
    return parse_number(t)


def group_rows(words: list[Word]) -> list[list[Word]]:
    rows: list[list[Word]] = []
    for w in sorted(words, key=lambda w: ((w.bbox[1] + w.bbox[3]) / 2, w.bbox[0])):
        mid = (w.bbox[1] + w.bbox[3]) / 2
        if rows and abs(mid - rows[-1][0].bbox[1] / 2 - rows[-1][0].bbox[3] / 2) <= _ROW_TOLERANCE:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [sorted(r, key=lambda w: w.bbox[0]) for r in rows]


def _split_row(words: list[Word], label_limit: float) -> tuple[list[Word], list[tuple[Word, object]]]:
    """Label words (left of the first value) and value words (numeric, from the right)."""
    values: list[tuple[Word, object]] = []
    for i in range(len(words) - 1, -1, -1):
        w = words[i]
        if w.bbox[0] < label_limit:
            break
        if i > 0 and words[i - 1].text.lower().rstrip(".") in {"note", "notes", "page", "pages"}:
            break  # "Refer note 1#", "on page 134": a reference, not a value
        try:
            values.append((w, _numeric(w.text)))
        except NumberParseError:
            break
    values.reverse()
    label_words = words[: len(words) - len(values)]
    return label_words, values


def _cluster(words: list[Word]) -> list[float]:
    """Right edges shared by figures of at least two lines. Two figures of one line that end close
    together (a stamp or a signature beside the table) are not a column."""
    clusters: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w.bbox[2]):
        if clusters and w.bbox[2] - clusters[-1][-1].bbox[2] <= _COLUMN_TOLERANCE:
            clusters[-1].append(w)
        else:
            clusters.append([w])
    return [sum(w.bbox[2] for w in c) / len(c) for c in clusters
            if max(w.bbox[1] for w in c) - min(w.bbox[1] for w in c) > _ROW_TOLERANCE]


_NOTE_NUMBER = re.compile(r"^\d{1,2}(?:\.\d{1,2})?(?:\([a-z]\)|[a-z])?$")


def _unnamed_notes(data: list[tuple[list[Word], list[Word], list[tuple[Word, object]]]], rights: list[float]) -> bool:
    """The first column holds note numbers though its heading was not recognised: small numbers that
    only go up, beside columns of amounts with paise."""
    if len(rights) < 3:
        return False
    notes: list[int] = []
    amounts = 0
    for _, _, vals in data:
        for w, _ in vals:
            if abs(w.bbox[2] - rights[0]) <= _COLUMN_TOLERANCE:
                if not _NOTE_NUMBER.match(w.text):
                    return False
                notes.append(int(re.match(r"\d+", w.text).group()))
            else:
                amounts += bool(re.search(r"\.\d{2}\)?$", w.text))
    rising = sum(b > a for a, b in zip(notes, notes[1:], strict=False))
    return len(notes) >= 5 and rising >= 0.8 * (len(notes) - 1) and amounts >= 2 * len(notes)


def _column_edges(words: list[Word]) -> list[float]:
    """The right edges of the columns, from the figures. A dash can stand at the left or the middle of
    its column, where it would look like a column of its own; it makes one only when no figures
    are printed near it."""
    figures = _cluster([w for w in words if w.text not in _DASHES])
    if len(figures) < 2:
        return _cluster(words)
    reach = 0.6 * min(b - a for a, b in zip(figures, figures[1:], strict=False))
    dashes = _cluster([w for w in words if w.text in _DASHES])
    return sorted([*figures, *(d for d in dashes if all(abs(d - f) > reach for f in figures))])


def _month(word: Word) -> int | None:
    if (d := _DATE.match(word.text) or _DATE_SHORT.match(word.text)) and 1 <= int(d.group(1)) <= 12:
        return int(d.group(1))
    if m := _MONTH_YEAR.match(word.text):
        name = m.group(1).upper()
        return _MONTHS.get(name) or _SHORT_MONTHS.get(name)
    if m := _DAY_MONTH.match(word.text):
        return _MONTHS.get(m.group(1).upper())
    name = word.text.strip(",.#*").upper()
    return _MONTHS.get(name) or _SHORT_MONTHS.get(name)


def _year_of(word: Word) -> int | None:
    """The four-digit year a header word states: "2026", "FY2026" or "FY26"."""
    text = word.text.strip("#*,.")
    if m := _DATE.match(word.text) or _DATE_SHORT.match(word.text):
        return int(m.group(2)) % 100 + (int(m.group(2)) // 100 or 20) * 100
    if (m := _MONTH_YEAR.match(word.text)) and _month(word):
        return int(m.group(2)) % 100 + (int(m.group(2)) // 100 or 20) * 100
    if m := _DAY_YEAR.match(word.text):
        return int(m.group(1))
    if m := _FY_SHORT.match(text):
        return 2000 + int(m.group(1))
    if _YEAR.match(text):
        return int(re.sub(r"^(?:FY|FISCAL)", "", text, flags=re.I)[:4])
    return None


def _fiscal_words(words: list[Word]) -> bool:
    """"Fiscal", "FY" or "Financial Year" among the words."""
    texts = [w.text.strip(",.#*:").lower() for w in words]
    if any(t in _FISCAL_WORDS for t in texts):
        return True
    return any(a == "financial" and b in {"year", "years"} for a, b in zip(texts, texts[1:], strict=False))


def _phrases(header: list[Word]) -> list[tuple[list[Word], BBox]]:
    """Split each header line into phrases at large gaps; each phrase gets its x-span."""
    out = []
    for line in group_rows(header):
        current = [line[0]]
        for w in line[1:]:
            # In narrow columns "January 31, March 31, March 31," runs together: each month starts a
            # new heading, or every column would take the last month.
            if w.bbox[0] - current[-1].bbox[2] > _COLUMN_TOLERANCE or (_month(w) and any(_month(c) for c in current)):
                out.append(current)
                current = [w]
            else:
                current.append(w)
        out.append(current)
    return [(p, (min(w.bbox[0] for w in p), min(w.bbox[1] for w in p),
                 max(w.bbox[2] for w in p), max(w.bbox[3] for w in p))) for p in out]


def _period_for(year_word: Word, phrases: list[tuple[list[Word], BBox]],
                not_month: int | None = None) -> tuple[str | None, bool]:
    """not_month: the month a neighbouring column with the same year already has; the next nearest
    month above is taken instead."""
    year = _year_of(year_word)
    if year is None:
        return None, False
    if _DATE.match(year_word.text) or _DATE_SHORT.match(year_word.text) or _MONTH_YEAR.match(year_word.text):
        # the date names its own month
        return _named_period(year, _month(year_word))
    yc = (year_word.bbox[0] + year_word.bbox[2]) / 2
    month = None
    fiscal = year_word.text.strip("#*,.").upper().startswith("F")  # "FY2026", "FY26"
    # Same phrase: "June 30, 2026#" or "March 31, 2025"; "Fiscal 2026" names the year to March 31.
    for words, _ in phrases:
        if year_word in words:
            earlier = [w for w in words if w.bbox[0] < year_word.bbox[0]]
            before = [m for w in earlier if (m := _month(w))]
            month = before[-1] if before else None
            fiscal = fiscal or (month is None and _fiscal_words(earlier))
    if month is None:
        # Month phrase on a line just above, nearest horizontally (0 when its span covers the year):
        # "For the year ended March 31," is centred over "2026 2025 2024". "Fiscal" above the
        # years ("Fiscal" over "2026 2025 2024") names March 31 the same way.
        above = []
        for words, box in phrases:
            gap_y = year_word.bbox[1] - box[3]
            m = next((_month(w) for w in reversed(words) if _month(w)), None)
            if m is None and _fiscal_words(words):
                m = 3
            if m and m != not_month and -5 <= gap_y < 40:  # the boxes of two close lines overlap a little
                gap_x = max(box[0] - yc, yc - box[2], 0)
                if gap_x <= 80:
                    above.append((gap_x, gap_y, m))
        month = min(above)[2] if above else None
    if month is None and fiscal:
        month = 3
    return _named_period(year, month)


def _named_period(year: int, month: int | None) -> tuple[str | None, bool]:
    if month is None:
        return None, False
    if month == 3:
        return f"FY{year % 100:02d}", False
    name = next(k for k, v in _MONTHS.items() if v == month)
    return f"{name[:3].title()}-{year}", True


def _is_prose(line: list[Word]) -> bool:
    """A line of running text: many words with no column gap between them. Column headings
    are short phrases separated by wide gaps."""
    words = sorted(line, key=lambda w: w.bbox[0])
    if len(words) < 10:
        return False
    return max(b.bbox[0] - a.bbox[2] for a, b in zip(words, words[1:], strict=False)) < 12


def _header_block(header: list[Word]) -> list[Word]:
    """The closely spaced lines directly above the table. A sentence further up can also name
    years ("for the six months ended September 30, 2026 and ... March 31, 2025") that happen to
    sit over a column; it is separated from the column headings by a wider gap."""
    lines = sorted(group_rows(header), key=lambda line: line[0].bbox[1])
    with_year = [i for i, line in enumerate(lines) if any(_year_of(w) is not None for w in line)]
    if not with_year:
        return []
    lowest = with_year[-1]  # the year line; labels such as "ASSETS" may sit between it and the rows
    block = [lines[lowest]]
    for line in reversed(lines[:lowest]):
        if block[-1][0].bbox[1] - line[0].bbox[1] > _HEADER_LINE_GAP or _is_prose(line):
            break  # a wider gap, or a sentence printed right above the headings
        block.append(line)
    return [w for line in block for w in line]


_CUT_DATE = re.compile(r"^\d{1,2}[-./](?:(?:\d{1,2}|[A-Za-z]{3,9})[-./]\d{0,3})?$")  # "31-03-" and "31-"


def _join_broken_dates(header: list[Word]) -> list[Word]:
    """A narrow column can break a date: "31/03/202" over "5", "31-March-" over "2024". The pieces are
    read as one only when together they are a whole date."""
    out = list(header)
    lines = group_rows(header)
    for line in lines:
        for i, top in enumerate(line):
            if not _CUT_DATE.match(top.text):
                continue
            left = top.bbox[0]  # the words of the same heading before it: "As at 31-March-"
            for w in reversed(line[:i]):
                if left - w.bbox[2] > _COLUMN_TOLERANCE / 2:
                    break
                left = w.bbox[0]
            for low in header:
                gap = low.bbox[1] - top.bbox[1]
                whole = top.text + low.text
                if 0 < gap <= _HEADER_LINE_GAP and low.text[:1].isdigit() and low.bbox[0] < top.bbox[2] \
                        and low.bbox[2] > left and (_DATE.match(whole) or _MONTH_YEAR.match(whole)):
                    out[out.index(top)] = replace(top, text=whole)
                    if low in out:
                        out.remove(low)
                    break
    return out


# "2,464.9" over "2", "1,163." over "71": a narrow column broke the figure before its second decimal.
_CUT_FIGURE = re.compile(r"^\(?-?\d{1,3}(?:,\d{2,3})+\.\d?$")


def _join_broken_figures(words: list[Word]) -> list[Word]:
    """The two pieces are read as one figure only when together they have exactly two decimals and
    the second stands directly under the first."""
    out = list(words)
    for top in words:
        if not _CUT_FIGURE.match(top.text):
            continue
        missing = 2 - len(top.text.rsplit(".", 1)[1])
        tail = re.compile(rf"^\d{{{missing}}}\)?$")
        under = [w for w in out if tail.match(w.text) and 0 < w.bbox[1] - top.bbox[1] <= _HEADER_LINE_GAP
                 and w.bbox[0] >= top.bbox[0] - 2 and w.bbox[2] <= top.bbox[2] + 6]
        if len(under) != 1:
            continue
        low = under[0]
        box = (min(top.bbox[0], low.bbox[0]), top.bbox[1], max(top.bbox[2], low.bbox[2]), low.bbox[3])
        out[out.index(top)] = replace(top, text=top.text + low.text, bbox=box)
        out.remove(low)
    return out


def _outer_columns(data: list[tuple[list[Word], list[Word], list[tuple[Word, object]]]],
                   rights: list[float]) -> list[int] | None:
    """Statements set with two columns under each date, the parts of an amount in the inner one and
    the amount itself in the outer one: the outer columns, when they carry most of the rows."""
    if len(rights) < 4 or len(rights) % 2:
        return None
    filled = [0] * len(rights)
    for _, _, vals in data:
        for i in {min(range(len(rights)), key=lambda k: abs(rights[k] - w.bbox[2])) for w, _ in vals}:
            filled[i] += 1
    inner, outer = filled[0::2], filled[1::2]
    if min(outer) >= 5 and all(i * 2 <= o for i, o in zip(inner, outer, strict=True)):
        return list(range(1, len(rights), 2))
    return None


def _join_broken_months(header: list[Word]) -> list[Word]:
    """A narrow column can break a month inside the word: "Septemb" over "er 30,". The two pieces
    are read as one word, only when together they spell a month and neither does alone."""
    out = _join_broken_dates(header)
    for top in list(out):
        piece = top.text.upper()
        if len(piece) < 3 or not piece.isalpha() or piece in _MONTHS:
            continue
        for low in list(out):
            gap = low.bbox[1] - top.bbox[1]
            if 0 < gap <= _HEADER_LINE_GAP and low.bbox[0] < top.bbox[2] and low.bbox[2] > top.bbox[0] \
                    and (month := piece + low.text.strip(",.").upper()) in _MONTHS:
                # It keeps the height of its first line: the year stands beside the second one.
                box = (min(top.bbox[0], low.bbox[0]), top.bbox[1], max(top.bbox[2], low.bbox[2]), top.bbox[3])
                out[out.index(top)] = replace(top, text=month.title(), bbox=box)
                out.remove(low)
                break
    return out


def _periods(header: list[Word], rights: list[float]) -> list[Column]:
    header = _join_broken_months(header)
    years = [w for w in _header_block(header) if _year_of(w) is not None]
    phrases = _phrases(header) if header else []
    in_order = _years_in_order(years, rights)
    cols: list[Column] = []
    words: list[Word | None] = []
    for i, right in enumerate(rights):
        near = [w for w in years if abs(w.bbox[2] - right) <= 60]
        if in_order is None and not near:
            cols.append(Column(right, None, False))
            words.append(None)
            continue
        year_word = in_order[i] if in_order else min(near, key=lambda w: abs(w.bbox[2] - right))
        period, stub = _period_for(year_word, phrases)
        cols.append(Column(right, period, stub))
        words.append(year_word)
    if in_order:
        cols = _same_year_twice(cols, words, phrases)
    seen = [c.period for c in cols if c.period]
    dupes = {p for p in seen if seen.count(p) > 1}
    # Two columns with one period means the header was misread: leave both unlabelled.
    return [Column(c.right, None, False) if c.period in dupes else c for c in cols]


def _years_in_order(years: list[Word], rights: list[float]) -> list[Word] | None:
    """The years of one heading line, one for each column, left to right. Headings centred over
    right-aligned figures can stand nearer to the next column than to their own (a wide
    figure starts well left of its heading's centre), so where the line has exactly one year
    for every column the order decides, not the distance."""
    if len(rights) < 2:
        return None
    for line in reversed(sorted(group_rows(years), key=lambda ln: ln[0].bbox[1])):
        if len(line) == len(rights) and all(abs(w.bbox[2] - r) <= 80 for w, r in zip(line, rights, strict=True)):
            return line
    return None


def _same_year_twice(cols: list[Column], words: list[Word | None],
                     phrases: list[tuple[list[Word], BBox]]) -> list[Column]:
    """"As at May 31," over the first 2026 and "As at March 31," over the other years: the second
    2026 stands nearer to the first heading. The column directly under its heading keeps it and the
    other one takes the next heading."""
    out = list(cols)
    for a, b in zip(range(len(cols)), range(1, len(cols)), strict=False):
        first, second = out[a], out[b]
        if first.period is None or first.period != second.period or words[b] is None:
            continue
        month = 3 if not first.is_stub else next(i for k, i in _MONTHS.items()
                                                 if k[:3].title() == first.period[:3])
        period, stub = _period_for(words[b], phrases, not_month=month)
        if period and period != first.period:
            out[b] = Column(second.right, period, stub)
    return out


def _row_unit(label: str) -> Unit | None:
    if re.search(r"(?:^|\s)%(?:\s|$)|\(%\)|\bin %", label):
        return Unit.PERCENT
    if re.search(r"\bTimes\b|\(x\)", label):
        return Unit.MULTIPLE
    if re.search(r"\(in ₹\)|\bin ₹\)?$", label):
        return Unit.RUPEE
    return detect_unit(label)


# "Non-Current Liabilities", "(B) Current liabilities": a heading that qualifies the rows below it,
# so a plain "Borrowings" row can be told apart from the other "Borrowings" row.
_GROUP = re.compile(r"^(?:\(?[a-z0-9]{1,3}[.)]\s*|\d{1,2}\s+)?(non\s*-?\s*current|current)\s+(liabilities|assets)$",
                    re.I)
# "1. Shareholders' Funds" (the older statement format): the "Total" row below it is total equity.
_FUNDS_HEADING = re.compile(r"^(?:\(?[a-z0-9]{1,3}[.)]\s*|\d{1,2}\s+)?(?:equity )?shareholders?['’]?s?['’]? ?funds?:?$",
                            re.I)
_HEADER_LINE_GAP = 18.0  # points between the tops of two lines of one column heading
# "Earnings per equity share", also numbered ("XV. Restated earnings per equity") and wrapped
# before "share".
_EPS_HEADING = re.compile(r"^(?:[IVX]{1,5}\.?\s+|\d{1,2}\.?\s+|[A-H]\s+)?(?:restated )?(?:basic (?:and|&) diluted )?"
                          r"earnings? per (?:equity(?: shares?\b|$)|shares?\b)", re.I)
# "Number of shares used in computing earnings per share": the "Basic" and "Diluted" rows below it are
# share counts, not earnings per share.
_SHARE_COUNT_HEADING = re.compile(r"\b(?:number|nos?\.?) of (?:equity )?shares\b", re.I)
_NOTES_HEADING = re.compile(r"^(?:notes?|note\s*no\.?|ref\.?)$", re.I)

# A row name ending in one of these words is unfinished: it continues on the next line.
_SERIAL = re.compile(r"^\d{1,2}\.?\s+[A-Za-z]")
_FOOTNOTE = re.compile(r"\(\s*\d{1,2}\s*\)?$|\(\s*\d{1,2}\s*\)|\(\s*\d{1,2}(?:\s*[-+=–]\s*\d{1,2})+\s*\)")
_CONTINUES = re.compile(r"(?:\b(?:for|the|of|and|in|on|to|from|by|with|before|after|at|than)|[/,(-])$", re.I)


_ONLY_WORKING = re.compile(r"^\(\s*(?:[IVX]{1,5}|\d{1,2})(?:\s*[+\-–=]\s*(?:[IVX]{1,5}|\d{1,2}))+\s*\)$")
_COMPANY_WORD = re.compile(r"^(?:Limited|Ltd\.?|Inc\.?|PLC)$", re.I)


def read_table(page: Page, *, min_value_columns: int = 2) -> Table | None:
    """Read the main numeric table on a page, or None if the page has none."""
    table = _read_table(page, min_value_columns)
    if table is None or any(c.period for c in table.columns):
        return table
    # Two tables on one page (a peer comparison above a KPI table): the first sets the columns and
    # no period is found. Read the part below a later line of period headings on its own.
    lines = sorted(group_rows(page.words), key=lambda line: line[0].bbox[1])
    year_lines = [line for line in lines if sum(_year_of(w) is not None for w in line) >= 2]
    rows_y = [r.y for r in table.rows]
    for line in reversed(year_lines):
        y = line[0].bbox[1]
        above = [ry for ry in rows_y if ry < y]
        if not above or not any(ry > y for ry in rows_y):
            continue
        cut = max(above) + 4  # just below the last row of the table above
        part = replace(page, words=[w for w in page.words if w.bbox[1] > cut])
        lower = _read_table(part, min_value_columns)
        if lower is not None and any(c.period for c in lower.columns):
            top = _read_table(replace(page, words=[w for w in page.words if w.bbox[1] <= cut]), min_value_columns)
            return replace(lower, above=top)
    return table


def _read_table(page: Page, min_value_columns: int) -> Table | None:
    # Broken dates are joined first: "31/03/202" over "6" would leave "6 5 4", a line that looks like data.
    words = _join_broken_dates(page.words) if any(_CUT_DATE.match(w.text) for w in page.words) else page.words
    if any(_CUT_FIGURE.match(w.text) for w in words):
        words = _join_broken_figures(words)
    rows = group_rows(words)
    label_limit = page.width * 0.25  # values never start in the left quarter of the page
    parsed = [(r, *_split_row(r, label_limit)) for r in rows]

    def is_header(vals: list[tuple[Word, object]]) -> bool:
        return all(_YEAR.match(w.text) for w, _ in vals)

    months = [w for w in _join_broken_months(words) if _month(w)] if any(_DAY_ONLY.match(w.text) for w in words) else []

    def is_dates(vals: list[tuple[Word, object]]) -> bool:
        """"31 March  31 March", or "30  31" over "September  March": a heading cut before its years."""
        def dated(w: Word) -> bool:
            return bool(_DAY_ONLY.match(w.text)) and any(
                (abs(m.bbox[1] - w.bbox[1]) <= _ROW_TOLERANCE and 0 <= m.bbox[0] - w.bbox[2] <= 8)
                or (0 < m.bbox[1] - w.bbox[1] <= _HEADER_LINE_GAP and m.bbox[0] < w.bbox[2] and m.bbox[2] > w.bbox[0])
                for m in months)
        return bool(vals) and all(dated(w) for w, _ in vals)

    parsed = [(r, lw, [] if is_dates(vals) else vals) for r, lw, vals in parsed]
    data = [(r, lw, vals) for r, lw, vals in parsed if len(vals) >= min_value_columns and not is_header(vals)]
    if len(data) < 2:
        return None

    rights = _column_edges([w for _, _, vals in data for w, _ in vals])
    first_y = min(r[0].bbox[1] for r, _, _ in data)
    last_y = max(r[0].bbox[3] for r, _, _ in data)
    header = [w for r in rows if r[0].bbox[1] < first_y and r[0].bbox[1] > first_y - 120 for w in r]
    # A column headed "Notes" holds note numbers (18, 20(a), 22.1), not amounts.
    notes = [w for w in header if _NOTES_HEADING.match(w.text)]
    note_right = next((r for r in rights[:1] for w in notes if w.bbox[0] - 15 <= r <= w.bbox[2] + 15), None)
    if note_right is None and _unnamed_notes(data, rights):
        note_right = rights[0]
    if note_right is not None:
        rights = rights[1:]
        parsed = [(r, lw, [(w, v) for w, v in vals if abs(w.bbox[2] - note_right) > _COLUMN_TOLERANCE])
                  for r, lw, vals in parsed]
    if len(rights) < min_value_columns:
        return None
    # Columns headed by company names ("... Limited") compare peers for one period: a year in the
    # caption above names that period, not the columns.
    company_columns = sum(bool(_COMPANY_WORD.match(w.text)) for w in header) >= 2
    columns = [Column(r, None, False) for r in rights] if company_columns else _periods(header, rights)
    if not company_columns and any(c.period is None for c in columns) and (outer := _outer_columns(data, rights)):
        dated = _periods(header, [rights[i] for i in outer])
        if all(c.period for c in dated):
            columns = [Column(r, None, False) for r in rights]
            for i, c in zip(outer, dated, strict=True):
                columns[i] = c

    caption_text = " ".join(w.text for w in header) or page.text[:600]
    unit = detect_unit(caption_text)
    if unit is None:  # a heading of many short lines pushes the "(₹ in lakhs)" above it further up
        for line in reversed([r for r in rows if first_y - 170 < r[0].bbox[1] <= first_y - 120]):
            text = " ".join(w.text for w in line)
            short = len(line) <= 6 or re.match(r"\(?\s*(?:all )?(?:amounts?|figures)\b", text, re.I)
            if short and (unit := detect_unit(text)) is not None:
                caption_text = f"{text} {caption_text}"
                break

    parsed = _drop_schedule_marks(parsed)
    table_rows: list[Row] = []
    pending_label = ""
    context: str | None = None
    serial_open = False  # the last row read is a numbered row whose name may still wrap
    for words, label_words, vals in parsed:
        label = " ".join(w.text for w in label_words).strip()
        if vals and (is_header(vals) or words[0].bbox[1] < first_y or words[0].bbox[1] > last_y):
            vals = []  # header years, page numbers and footnotes are not table values
        if not vals:
            if table_rows and label and not table_rows[-1].label and label_words[0].text[:1] not in "0123456789" \
                    and 0 < (words[0].bbox[1] + words[0].bbox[3]) / 2 - table_rows[-1].y < _HALF_LINE:
                # The figures are set half a line above their own name, not on it.
                table_rows[-1].label = label
                table_rows[-1].unit = table_rows[-1].unit or _row_unit(label)
                pending_label = ""
                continue
            if table_rows and label and _CONTINUES.search(table_rows[-1].label) and len(label) < 60 \
                    and not any(ch.isdigit() for ch in label) and words[0].bbox[1] <= last_y + 20:
                # The previous row's name runs onto this line: "... after tax for" / "the year/period".
                table_rows[-1].label = f"{table_rows[-1].label} {label}"
                table_rows[-1].unit = table_rows[-1].unit or _row_unit(table_rows[-1].label)  # "(₹ in" / "lakhs)"
                pending_label = ""
                continue
            if label and _SERIAL.match(label):
                serial_open = False  # a numbered row read without figures: later lines are not ours
            if serial_open and label and _SERIAL.match(table_rows[-1].label) and not label[0].isdigit() \
                    and len(label) < 60 and not any(ch.isdigit() for ch in _FOOTNOTE.sub("", label)) \
                    and words[0].bbox[1] <= last_y + 20:
                # Numbered rows ("13 EBITDA % NON-GAAP ..."): a line with no figures and no number of
                # its own is the rest of the numbered row's name ("margin(13)"); the next row has a number.
                table_rows[-1].label = f"{table_rows[-1].label} {label}"
                table_rows[-1].unit = table_rows[-1].unit or _row_unit(table_rows[-1].label)  # "(₹ in" / "lakhs)"
                pending_label = ""
                continue
            if group := _GROUP.match(label):
                kind = "non-current" if group.group(1).lower().startswith("non") else "current"
                context = kind if group.group(2).lower() == "liabilities" else None
            elif _FUNDS_HEADING.match(label):
                context = "equity"
            elif _EPS_HEADING.match(label) or (pending_label and _EPS_HEADING.match(f"{pending_label} {label}")):
                context = "eps"  # on one line, or "X. Restated Earnings" over "per share"
            elif context == "eps" and _SHARE_COUNT_HEADING.search(label):
                context = None
            # A label that wraps onto the next line, or a heading; carried into the next row.
            pending_label = label if label and not label[0].isdigit() and len(label) < 120 else ""
            continue
        if len(vals) == 1 and len(rights) >= 3 and _EPS_HEADING.match(label):
            context = "eps"  # the heading's one figure is the face value, "(Face value of Rs.2 each)"
            pending_label = ""
            continue
        cells = []
        for w, v in vals:
            col = min(range(len(rights)), key=lambda i: abs(rights[i] - w.bbox[2]))
            cells.append(Cell(w.text, v, w.bbox, col))
        full_label = label if label else pending_label
        if pending_label and _ONLY_WORKING.match(label):
            # The name is on the line above and only its working is beside the figures:
            # "Restated profit before exceptional item and tax" / "(III + IV = V)  4,106.23 ..."
            full_label = f"{pending_label} {label}"
        elif re.match(r"^depreciation (?:and|&)$", pending_label, re.I) and label.lower().startswith("amorti"):
            full_label = f"{pending_label} {label}"
        bbox = None
        if label_words:
            bbox = (min(w.bbox[0] for w in label_words), min(w.bbox[1] for w in label_words),
                    max(w.bbox[2] for w in label_words), max(w.bbox[3] for w in label_words))
        table_rows.append(Row(full_label, bbox, cells, (words[0].bbox[1] + words[0].bbox[3]) / 2, words,
                              _row_unit(label), context))
        serial_open = bool(_SERIAL.match(full_label))
        pending_label = ""
    numbered = _centred_numbered_rows(parsed, rights, header, first_y, last_y, label_limit)
    if numbered is not None:
        table_rows = numbered
    else:
        table_rows = _join_split_rows(table_rows, len(columns))
        _name_centred_rows(table_rows, parsed, header, last_y)
    _name_totals(table_rows)
    _mark_footing(table_rows, len(columns))
    return Table(page.number, unit, caption_text[:300] if unit else None, columns, table_rows, company_columns)


# A column of schedule numbers between the names and the figures: "S", "XXI", "I.11", "XV(A)".
_SCHEDULE_MARK = re.compile(r"^(?:[A-Z]{1,2}|[IVXL]{1,7}(?:\([A-Z]\))?|[IVX]{1,4}[.-]\d{1,2})$")
_MARKS_IN_COLUMN = 5  # so many names must end in a mark at the same place before it is taken as a column


def _drop_schedule_marks(parsed: list[tuple[list[Word], list[Word], list[tuple[Word, object]]]]
                         ) -> list[tuple[list[Word], list[Word], list[tuple[Word, object]]]]:
    """Take the schedule numbers out of the row names. They count as a column only when several rows carry
    one at the same place, away from the name: "Other income  S" but never "Total income (A)"."""
    def mark(label_words: list[Word], vals: list[tuple[Word, object]]) -> Word | None:
        if not vals or not label_words or not _SCHEDULE_MARK.match(label_words[-1].text):
            return None
        last = label_words[-1]
        return last if len(label_words) == 1 or last.bbox[0] - label_words[-2].bbox[2] > 6 else None

    marks = [m for _, lw, vals in parsed if (m := mark(lw, vals)) is not None]

    def centre(w: Word) -> float:
        return (w.bbox[0] + w.bbox[2]) / 2

    def in_column(w: Word) -> bool:
        return sum(abs(centre(w) - centre(o)) <= 10 for o in marks) >= _MARKS_IN_COLUMN

    return [(r, lw[:-1] if (m := mark(lw, vals)) is not None and in_column(m) and len(lw) > 1 else lw, vals)
            for r, lw, vals in parsed]


_WORKING = r"(?: ?\(?[A-Z](?: ?\+ ?[A-Z])+\)?)?"  # "TOTAL (A+B+C)"
_BARE_TOTAL_ROW = re.compile(rf"^(?:grand )?(?:total|t o t a l):?{_WORKING}$", re.I)


def _figures_of(row: Row) -> dict[int, Decimal]:
    # A stray dash beside a figure (an empty note column) never replaces the figure.
    out: dict[int, Decimal] = {}
    for c in row.cells:
        if isinstance(c.value, Decimal) and not (c.column in out and c.text in _DASHES):
            out[c.column] = c.value
    return out


_FUNDING = {"equity", "non-current", "current"}  # headings of a balance sheet's first half


_SHARE_CAPITAL_ROW = re.compile(r"\bshare capital\b", re.I)


def _name_totals(rows: list[Row]) -> None:
    """Totals the statement prints without a name of their own, named only where the figures prove
    what they are. The older balance sheet prints a bare "Total" twice, under the liabilities and
    under the assets; when both agree in every column (they differ by rounding at most) the second
    is total assets. The figure under share capital and reserves with no name is total equity when
    it is their sum in every column."""
    totals = [r for r in rows if _BARE_TOTAL_ROW.match(r.label)]
    # Two equal totals prove nothing outside a balance sheet: a revenue split prints them as well.
    if len(totals) == 2 and any(r.context in _FUNDING or _SHARE_CAPITAL_ROW.search(r.label) for r in rows):
        first, second = _figures_of(totals[0]), _figures_of(totals[1])
        if len(first) >= 2 and first.keys() == second.keys() \
                and all(first[k] and abs(first[k] - second[k]) <= Decimal("0.05") for k in first):
            totals[1].context = "assets"
    funded = next((r for r in reversed(rows) if r.context == "current" and _SIDE_TOTAL.match(r.label)), None)
    last = rows[-1] if rows else None
    if funded is not None and last is not None and not last.label and last.context is None:
        # The assets close with a figure that has no name at all; it equals the other side in every column.
        mine, other = _figures_of(last), _figures_of(funded)
        if len(mine) >= 2 and mine == other and all(mine.values()):
            last.label, last.context = "Total", "assets"
    _name_income_totals(rows)
    for i, row in enumerate(rows):
        if row.label or row.context != "equity" or i < 2:
            continue
        parts = [r for r in rows[:i] if r.context == "equity"]
        figures = _figures_of(row)
        if len(parts) >= 2 and len(figures) >= 2 and all(
                abs(sum((_figures_of(p).get(k, Decimal(0)) for p in parts), Decimal(0)) - v) <= Decimal("0.05")
                for k, v in figures.items()):
            row.label = "Total"


_REVENUE_ROW = re.compile(r"\brevenue from operations?\b|^(?:net )?sales\b", re.I)
_OTHER_INCOME_ROW = re.compile(r"\bother incomes?\b", re.I)
_INCOME_TOTAL_ROW = re.compile(r"^total (?:income|revenue)\b", re.I)
_PROFIT_BEFORE_ROW = re.compile(r"\bprofit\b.*\bbefore\b", re.I)


def _name_income_totals(rows: list[Row]) -> None:
    """The older profit and loss statement prints a bare "Total" under the income and another under the
    expenses. The first is total income when it is revenue plus other income in every column; the
    second is total expenses when it is total income less the profit printed on the next line."""
    totals = [i for i, r in enumerate(rows) if _BARE_TOTAL_ROW.match(r.label) and r.context is None]
    if not totals:
        return
    named = next((r for r in rows[:totals[0]] if _INCOME_TOTAL_ROW.match(r.label)), None)
    if named is not None:  # total income has its name, only the expenses are a bare "Total"
        _name_expenses_total(rows, totals[0], _figures_of(named))
        return
    revenue = next((r for r in rows[:totals[0]] if _REVENUE_ROW.search(r.label)), None)
    other = next((r for r in rows[:totals[0]] if _OTHER_INCOME_ROW.search(r.label)), None)
    if revenue is None or other is None:
        return
    a, b, income = _figures_of(revenue), _figures_of(other), _figures_of(rows[totals[0]])
    near = Decimal("0.05")
    if len(income) < 2 or any(k not in a or abs(a[k] + b.get(k, Decimal(0)) - v) > near for k, v in income.items()):
        return
    rows[totals[0]].label = "Total income"
    if len(totals) >= 2:
        _name_expenses_total(rows, totals[1], income)


def _name_expenses_total(rows: list[Row], at: int, income: dict[int, Decimal]) -> None:
    if at + 1 >= len(rows) or not _PROFIT_BEFORE_ROW.search(rows[at + 1].label):
        return
    spent, profit = _figures_of(rows[at]), _figures_of(rows[at + 1])
    if len(spent) >= 2 and all(k in income and k in profit and abs(income[k] - v - profit[k]) <= Decimal("0.05")
                               for k, v in spent.items()):
        rows[at].label = "Total expenses"


_SIDE_TOTAL = re.compile(rf"^(?:grand )?(?:total|t o t a l):?{_WORKING}$"
                         r"|^total (?:equity (?:and|&) liabilities|assets)\b", re.I)
_MIN_LINES = 5  # lines with an amount that must add up before a total proves anything


def _mark_footing(rows: list[Row], n_columns: int) -> None:
    """Mark the figures of a balance sheet side whose lines add up to its printed total. A digit
    misread anywhere on that side, or a line left out, would break the sum, so it confirms every
    line in it. Subtotals (a figure equal to the sum of the lines just above) are not added twice."""
    tolerance = Decimal("0.05")
    for column in range(n_columns):
        side: list[Row] = []
        amounts: list[Decimal] = []
        for row in rows:
            value = _figures_of(row).get(column)
            if value is None:
                continue
            if _SIDE_TOTAL.match(row.label):
                if len(amounts) >= _MIN_LINES and abs(sum(amounts) - value) <= tolerance:
                    for r in [*side, row]:
                        r.foots = r.foots | {column}
                side, amounts = [], []
                continue
            side.append(row)
            if value == 0:
                continue
            running, is_subtotal = Decimal(0), False
            for k, amount in enumerate(reversed(amounts), start=1):
                running += amount
                if k >= 2 and abs(running - value) <= tolerance:
                    is_subtotal = True
                    break
            if not is_subtotal:
                amounts.append(value)


_REST_OF_NAME = re.compile(r"^(?:(?:amorti[sz]ation )?(?:expenses?|costs?|consumed)(?: [IVXL]+)?|[IVXL]+)$", re.I)
_SCHEDULE_TAIL = re.compile(r" [IVXL]{1,7}$")


def _join_split_rows(rows: list[Row], n_columns: int) -> list[Row]:
    """One printed row read as two: a name of two lines with most figures centred between them and one
    figure level with a line of the name. Joined when the lines are closer than a line of text and
    no column is filled twice."""
    out: list[Row] = []
    for row in rows:
        prev = out[-1] if out else None
        if prev is not None and prev.label and _ONLY_UNIT.match(row.label) and row.y - prev.y <= _LINE \
                and not {c.column for c in prev.cells} & {c.column for c in row.cells}:
            # "Revenue from Operations  7,886.25  22,303.06" over "(Rs. in Lakhs)  19,345.83  21,003.21"
            out[-1] = replace(prev, label=f"{prev.label} {row.label}", unit=prev.unit or row.unit,
                              cells=sorted([*prev.cells, *row.cells], key=lambda c: c.column),
                              words=[*prev.words, *row.words])
        elif prev is not None and prev.label and _REST_OF_NAME.match(row.label) and row.y - prev.y <= _LINE \
                and n_columns >= 3 and not {c.column for c in prev.cells} & {c.column for c in row.cells} \
                and len({c.column for c in [*prev.cells, *row.cells]}) == n_columns:
            # A cell set lower than its neighbours: "Depreciation and  132.49" over
            # "amortisation expense X  161.42  187.50  192.12". Together they fill every column once.
            rest = "" if re.fullmatch(r"[IVXL]+", row.label) else f" {_SCHEDULE_TAIL.sub('', row.label)}"
            out[-1] = replace(prev, label=prev.label + rest, unit=prev.unit or row.unit,
                              cells=sorted([*prev.cells, *row.cells], key=lambda c: c.column),
                              words=sorted([*prev.words, *row.words], key=lambda w: (w.bbox[1], w.bbox[0])))
        elif prev is not None and bool(prev.label) != bool(row.label) and abs(row.y - prev.y) <= _HALF_LINE \
                and not {c.column for c in prev.cells} & {c.column for c in row.cells}:
            named, bare = (prev, row) if prev.label else (row, prev)
            out[-1] = replace(named, cells=sorted([*named.cells, *bare.cells], key=lambda c: c.column),
                              words=sorted([*prev.words, *row.words], key=lambda w: (w.bbox[1], w.bbox[0])))
        else:
            out.append(row)
    return out


def _name_centred_rows(rows: list[Row], parsed: list[tuple[list[Word], list[Word], list[tuple[Word, object]]]],
                       header: list[Word], last_y: float) -> None:
    """Name rows whose name is printed half a line above and half a line below the figures, with a
    Unit column between: "EBITDA" / "(%)  15.88  16.55" / "Margin (4)". Used only under a Unit
    heading and only where a name line stands on both sides of the figures, so a name on the line
    above a row is never mistaken for it."""
    unit_head = next((w for w in header if _UNIT_HEADING.match(w.text)), None)
    if unit_head is None:
        return
    unit_x0 = unit_head.bbox[0] - 12

    def split(words: list[Word]) -> tuple[list[Word], list[Word]]:
        return [w for w in words if w.bbox[0] < unit_x0], [w for w in words if w.bbox[0] >= unit_x0]

    lines = [((ws[0].bbox[1] + ws[0].bbox[3]) / 2, *split(lw)) for ws, lw, vals in parsed if not vals]
    for row in rows:
        names, units = split([w for w in row.words if w.bbox[2] < min(c.bbox[0] for c in row.cells)])
        if names:
            continue  # the row has its own name beside the figures
        above = [(y, nm, un) for y, nm, un in lines if 0 < row.y - y <= _HALF_LINE]
        below = [(y, nm, un) for y, nm, un in lines if 0 < y - row.y <= _HALF_LINE and y <= last_y + 20]
        if not above or not (below and any(nm or un for _, nm, un in below)):
            continue
        near = sorted([*above, *below], key=lambda t: t[0])
        name = [w for _, nm, _ in near for w in nm]
        if not name:
            continue
        unit_text = " ".join(w.text for w in [w for _, _, un in above for w in un] + units
                             + [w for _, _, un in below for w in un])
        row.label = " ".join(w.text for w in name)
        row.label_bbox = (min(w.bbox[0] for w in name), min(w.bbox[1] for w in name),
                          max(w.bbox[2] for w in name), max(w.bbox[3] for w in name))
        row.unit = _row_unit(f"{row.label} {unit_text}")


_LINE = 14.0  # points: one line of text to the next
_ONLY_UNIT = re.compile(r"^\(\s*(?:(?:₹|rs\.?|inr)\s*)?in (?:rs\.? )?(?:lakhs?|lacs?|crores?|millions?)\s*\)$", re.I)
_HALF_LINE = 8.0  # points: closer than two lines of text, so the lines belong to one centred row
_SERIAL_WORD = re.compile(r"^\d{1,2}\.?$")
_UNIT_HEADING = re.compile(r"^units?$", re.I)


def _centred_numbered_rows(parsed: list[tuple[list[Word], list[Word], list[tuple[Word, object]]]],
                           rights: list[float], header: list[Word], first_y: float, last_y: float,
                           label_limit: float) -> list[Row] | None:
    """Rows of a numbered table whose names wrap above and below the line with the number.

    Some KPI tables centre each row vertically: "Return on Capital Employed" on one line, then
    "12  (in %)  17.55%  20.98%" on the next, then "(ROCE) (%)" below it, with a Unit column
    between the name and the figures. Read line by line, the name's first line joins the row
    above. Here every name line goes to the nearest numbered row instead. Used only when at
    least two numbered rows print their figures on a line that has no name of its own (the
    sign of this layout), and never if a row would end up with two figures in one column.
    """
    unit_head = next((w for w in header if _UNIT_HEADING.match(w.text)), None)
    unit_x0 = unit_head.bbox[0] - 12 if unit_head is not None else None
    lines = []
    eps_from: float | None = None  # where the "Earnings per equity share" heading stands
    for words, label_words, vals in parsed:
        y = (words[0].bbox[1] + words[0].bbox[3]) / 2
        if y < first_y - 25 or y > last_y + 25 or sum(_year_of(w) is not None for w in words) >= 2:
            continue  # outside the table, or its line of period headings
        text = " ".join(w.text for w in label_words)
        if not vals and _EPS_HEADING.match(text):
            eps_from = y
        elif not vals and eps_from is not None and _SHARE_COUNT_HEADING.search(text):
            eps_from = None
        name = [w for w in label_words if unit_x0 is None or w.bbox[0] < unit_x0]
        units = [w for w in label_words if unit_x0 is not None and w.bbox[0] >= unit_x0]
        serial = name[0] if name and _SERIAL_WORD.match(name[0].text) and name[0].bbox[0] < label_limit \
            and (len(name) == 1 or name[1].bbox[0] > name[0].bbox[2]) else None
        if serial is not None:
            name = name[1:]
        if any(_YEAR.match(w.text) for w, _ in vals) and len(vals) == len([v for v in vals if _YEAR.match(v[0].text)]):
            vals = []  # header years
        lines.append((y, serial, name, units, vals, words))
    serial_x = [ln[1].bbox[0] for ln in lines if ln[1] is not None]
    if len(serial_x) < 4:
        return None
    col_x = max(set(round(x) for x in serial_x), key=lambda x: sum(abs(s - x) <= 3 for s in serial_x))
    lines = [(y, sr if sr is not None and abs(sr.bbox[0] - col_x) <= 3 else None,
              ([sr] if sr is not None and abs(sr.bbox[0] - col_x) > 3 else []) + nm, un, vals, words)
             for y, sr, nm, un, vals, words in lines]
    if sum(1 for _, sr, nm, _, vals, _ in lines if sr is not None and vals and not nm) < 2:
        return None

    items: list[dict] = []  # one per numbered line, and one per unnumbered line with a name and figures
    for y, sr, nm, un, vals, words in lines:
        if sr is not None or (nm and vals):
            items.append({"y": y, "serial": sr, "names": [(y, nm)] if nm else [], "units": list(un),
                          "vals": list(vals), "words": list(words)})
    if not items:
        return None
    anchors = [it for it in items if it["serial"] is not None]
    last_figures = max(it["y"] for it in items if it["vals"]) if any(it["vals"] for it in items) else last_y
    for y, sr, nm, un, vals, words in lines:
        if sr is not None or (nm and vals):
            continue
        if vals:  # figures with no name: they belong to the nearest numbered row
            target = min(anchors, key=lambda it: abs(it["y"] - y))
            target["vals"].extend(vals)
        elif nm:
            target = min(items, key=lambda it: abs(it["y"] - y))
            named = any(t == target["y"] for t, _ in target["names"])
            if abs(target["y"] - y) > 14 or (y > last_figures and named):
                continue  # a note or caption below the table, not part of a row's name
            target["names"].append((y, nm))
        else:
            target = min(items, key=lambda it: abs(it["y"] - y))
        target["units"].extend(un)
        target["words"].extend(words)

    rows: list[Row] = []
    eps_from = eps_from if eps_from is not None else float("inf")
    for it in sorted(items, key=lambda it: it["y"]):
        if not it["vals"]:
            continue
        cells, used = [], set()
        for w, v in sorted(it["vals"], key=lambda wv: wv[0].bbox[0]):
            col = min(range(len(rights)), key=lambda i: abs(rights[i] - w.bbox[2]))
            if col in used:
                return None  # two figures in one column: not this layout after all
            used.add(col)
            cells.append(Cell(w.text, v, w.bbox, col))
        name_words = [w for _, nm in sorted(it["names"], key=lambda t: t[0]) for w in nm]
        label = " ".join(w.text for w in name_words)
        if it["serial"] is not None:
            label = f"{it['serial'].text} {label}".strip()
        bbox = None
        if name_words:
            bbox = (min(w.bbox[0] for w in name_words), min(w.bbox[1] for w in name_words),
                    max(w.bbox[2] for w in name_words), max(w.bbox[3] for w in name_words))
        unit_text = " ".join(w.text for w in it["units"])
        rows.append(Row(label, bbox, cells, it["y"], sorted(it["words"], key=lambda w: (w.bbox[1], w.bbox[0])),
                        _row_unit(f"{label} {unit_text}".strip()), "eps" if it["y"] > eps_from else None))
    return rows
