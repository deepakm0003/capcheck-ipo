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
_FY_SHORT = re.compile(r"^FY(\d{2})[#*,.]*$", re.I)  # "FY26"
# "Fiscal 2026", "FY 2026", "Financial Year 2026": a year to March 31 with no month printed.
_FISCAL_WORDS = {"fiscal", "fiscals", "fy", "f.y.", "f.y"}
_MONTHS = {m: i for i, m in enumerate(
    ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
     "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"], start=1)}
_ROW_TOLERANCE = 3.0  # points: words whose vertical centres are this close share a row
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

    def find_rows(self, label_pattern: re.Pattern[str]) -> list[Row]:
        return [r for r in self.rows if label_pattern.search(r.label)]


def _numeric(text: str) -> object:
    """Decimal, PLACEHOLDER, or raises NumberParseError. A dash or "Nil" in a financial
    statement means a nil amount, so it reads as 0 (the citation still shows the dash)."""
    if text.endswith(".") and not text.endswith(".."):
        raise NumberParseError("sentence text, not a table value")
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


def _cluster(edges: list[float]) -> list[float]:
    clusters: list[list[float]] = []
    for x in sorted(edges):
        if clusters and x - clusters[-1][-1] <= _COLUMN_TOLERANCE:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    return [sum(c) / len(c) for c in clusters if len(c) >= 2]


def _month(word: Word) -> int | None:
    return _MONTHS.get(word.text.strip(",.#*").upper())


def _year_of(word: Word) -> int | None:
    """The four-digit year a header word states: "2026", "FY2026" or "FY26"."""
    text = word.text.strip("#*,.")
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
            if w.bbox[0] - current[-1].bbox[2] > _COLUMN_TOLERANCE:
                out.append(current)
                current = [w]
            else:
                current.append(w)
        out.append(current)
    return [(p, (min(w.bbox[0] for w in p), min(w.bbox[1] for w in p),
                 max(w.bbox[2] for w in p), max(w.bbox[3] for w in p))) for p in out]


def _period_for(year_word: Word, phrases: list[tuple[list[Word], BBox]]) -> tuple[str | None, bool]:
    year = _year_of(year_word)
    if year is None:
        return None, False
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
            if m and -1 <= gap_y < 40:
                gap_x = max(box[0] - yc, yc - box[2], 0)
                if gap_x <= 80:
                    above.append((gap_x, gap_y, m))
        month = min(above)[2] if above else None
    if month is None and fiscal:
        month = 3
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


def _join_broken_months(header: list[Word]) -> list[Word]:
    """A narrow column can break a month inside the word: "Septemb" over "er 30,". The two pieces
    are read as one word, only when together they spell a month and neither does alone."""
    out = list(header)
    for top in header:
        piece = top.text.upper()
        if len(piece) < 3 or not piece.isalpha() or piece in _MONTHS:
            continue
        for low in header:
            gap = low.bbox[1] - top.bbox[1]
            if 0 < gap <= _HEADER_LINE_GAP and low.bbox[0] < top.bbox[2] and low.bbox[2] > top.bbox[0] \
                    and (month := piece + low.text.strip(",.").upper()) in _MONTHS:
                box = (min(top.bbox[0], low.bbox[0]), top.bbox[1], max(top.bbox[2], low.bbox[2]), low.bbox[3])
                out[out.index(top)] = replace(top, text=month.title(), bbox=box)
                out.remove(low)
                break
    return out


def _periods(header: list[Word], rights: list[float]) -> list[Column]:
    header = _join_broken_months(header)
    years = [w for w in _header_block(header) if _year_of(w) is not None]
    phrases = _phrases(header) if header else []
    cols = []
    for right in rights:
        near = [w for w in years if abs(w.bbox[2] - right) <= 60]
        if not near:
            cols.append(Column(right, None, False))
            continue
        year_word = min(near, key=lambda w: abs(w.bbox[2] - right))
        period, stub = _period_for(year_word, phrases)
        cols.append(Column(right, period, stub))
    seen = [c.period for c in cols if c.period]
    dupes = {p for p in seen if seen.count(p) > 1}
    # Two columns with one period means the header was misread: leave both unlabelled.
    return [Column(c.right, None, False) if c.period in dupes else c for c in cols]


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
_GROUP = re.compile(r"^(?:\(?[a-z0-9]{1,3}[.)]\s*|\d{1,2}\s+)?(non[- ]?current|current)\s+(liabilities|assets)$", re.I)
_HEADER_LINE_GAP = 18.0  # points between the tops of two lines of one column heading
# "Earnings per equity share", also numbered ("XV. Restated earnings per equity") and wrapped
# before "share".
_EPS_HEADING = re.compile(r"^(?:[IVX]{1,5}\.\s+|\d{1,2}\.?\s+)?(?:restated )?(?:basic (?:and|&) diluted )?"
                          r"earnings per (?:equity(?: share\b|$)|share\b)", re.I)
_NOTES_HEADING = re.compile(r"^(?:notes?|note\s*no\.?|ref\.?)$", re.I)

# A row name ending in one of these words is unfinished: it continues on the next line.
_SERIAL = re.compile(r"^\d{1,2}\.?\s+[A-Za-z]")
_FOOTNOTE = re.compile(r"\(\s*\d{1,2}\s*\)?$|\(\s*\d{1,2}\s*\)")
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
            return lower
    return table


def _read_table(page: Page, min_value_columns: int) -> Table | None:
    rows = group_rows(page.words)
    label_limit = page.width * 0.25  # values never start in the left quarter of the page
    parsed = [(r, *_split_row(r, label_limit)) for r in rows]

    def is_header(vals: list[tuple[Word, object]]) -> bool:
        return all(_YEAR.match(w.text) for w, _ in vals)

    data = [(r, lw, vals) for r, lw, vals in parsed if len(vals) >= min_value_columns and not is_header(vals)]
    if len(data) < 2:
        return None

    rights = _cluster([w.bbox[2] for _, _, vals in data for w, _ in vals])
    first_y = min(r[0].bbox[1] for r, _, _ in data)
    last_y = max(r[0].bbox[3] for r, _, _ in data)
    header = [w for r in rows if r[0].bbox[1] < first_y and r[0].bbox[1] > first_y - 120 for w in r]
    # A column headed "Notes" holds note numbers (18, 20(a), 22.1), not amounts.
    notes = [w for w in header if _NOTES_HEADING.match(w.text)]
    note_right = next((r for r in rights[:1] for w in notes if w.bbox[0] - 15 <= r <= w.bbox[2] + 15), None)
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

    caption_text = " ".join(w.text for w in header) or page.text[:600]
    unit = detect_unit(caption_text)

    table_rows: list[Row] = []
    pending_label = ""
    context: str | None = None
    serial_open = False  # the last row read is a numbered row whose name may still wrap
    for words, label_words, vals in parsed:
        label = " ".join(w.text for w in label_words).strip()
        if vals and (is_header(vals) or words[0].bbox[1] < first_y or words[0].bbox[1] > last_y):
            vals = []  # header years, page numbers and footnotes are not table values
        if not vals:
            if table_rows and label and _CONTINUES.search(table_rows[-1].label) and len(label) < 60 \
                    and not any(ch.isdigit() for ch in label) and words[0].bbox[1] <= last_y + 20:
                # The previous row's name runs onto this line: "... after tax for" / "the year/period".
                table_rows[-1].label = f"{table_rows[-1].label} {label}"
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
                pending_label = ""
                continue
            if group := _GROUP.match(label):
                kind = "non-current" if group.group(1).lower().startswith("non") else "current"
                context = kind if group.group(2).lower() == "liabilities" else None
            elif _EPS_HEADING.match(label):
                context = "eps"
            # A label that wraps onto the next line, or a heading; carried into the next row.
            pending_label = label if label and not label[0].isdigit() and len(label) < 120 else ""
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
        table_rows = _join_split_rows(table_rows)
        _name_centred_rows(table_rows, parsed, header, last_y)
    return Table(page.number, unit, caption_text[:300] if unit else None, columns, table_rows, company_columns)


def _join_split_rows(rows: list[Row]) -> list[Row]:
    """One printed row read as two: a name of two lines with most figures centred between them and one
    figure level with a line of the name. Joined when the lines are closer than a line of text and
    no column is filled twice."""
    out: list[Row] = []
    for row in rows:
        prev = out[-1] if out else None
        if prev is not None and bool(prev.label) != bool(row.label) and abs(row.y - prev.y) <= _HALF_LINE \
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
    for words, label_words, vals in parsed:
        y = (words[0].bbox[1] + words[0].bbox[3]) / 2
        if y < first_y - 25 or y > last_y + 25:
            continue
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
    for y, sr, nm, un, vals, words in lines:
        if sr is not None or (nm and vals):
            continue
        if vals:  # figures with no name: they belong to the nearest numbered row
            target = min(anchors, key=lambda it: abs(it["y"] - y))
            target["vals"].extend(vals)
        elif nm:
            target = min(items, key=lambda it: abs(it["y"] - y))
            if abs(target["y"] - y) > 14:
                continue  # a note or caption below the table, not part of a row's name
            target["names"].append((y, nm))
        else:
            target = min(items, key=lambda it: abs(it["y"] - y))
        target["units"].extend(un)
        target["words"].extend(words)

    rows: list[Row] = []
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
                        _row_unit(f"{label} {unit_text}".strip())))
    return rows
