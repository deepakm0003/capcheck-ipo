"""An independent second reader for table cells printed once.

The first reader (PyMuPDF words grouped by position) decides a cell's row and column from where the
words stand. This one shares none of that code: pdfplumber's own text layer and the ruled lines the
page draws. For a cell the first reader could not confirm anywhere else, it reads the same table again
and must arrive at the same three things on its own: the digits, whose row they are in, and which
column heading they stand under. Agreement confirms the reading.

What it cannot show is that the prospectus printed the figure correctly, so it settles only figures
that no policy check or offer calculation depends on. A critical figure printed once still goes to a person.
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import pdfplumber

from capcheck.domain.records import Confidence
from capcheck.extract.basis_tables import _DATE_ROW, _FISCAL_ROW, DATE_COLUMNS, PEER_COLUMNS, BasisTables, _period
from capcheck.extract.candidates import FieldSpec, clean_label
from capcheck.extract.second_printing import SINGLE, settle_reading
from capcheck.extract.verify import FieldResult
from capcheck.pdf.model import BBox

log = logging.getLogger(__name__)
_MAX_PAGES = 12  # a prospectus has a handful of these tables; never read a whole file twice
_PEER_FIELD = re.compile(r"^peer_(?P<index>\d\d)_(?P<key>.+)$")
_COMMON = {"limited", "ltd", "india", "the", "and", "company", "co", "pvt", "private", "industries"}
_PASSED = "second reader: pdfplumber reads the same digits, row and column on page"


@dataclass(frozen=True)
class GridCell:
    bbox: BBox
    text: str
    ruled: bool = True


@dataclass(frozen=True)
class Grid:
    cells: list[GridCell]
    words: list[tuple[BBox, str]]  # this reader's own words, with their places


def ruled_tables(data: bytes) -> Callable[[int], Grid]:
    """The ruled cells of a page (1-based), read by pdfplumber when first asked for."""
    seen: dict[int, Grid] = {}

    def on(page: int) -> Grid:
        if page not in seen:
            seen[page] = Grid([], [])
            if len(seen) <= _MAX_PAGES:
                try:
                    with pdfplumber.open(io.BytesIO(data), pages=[page]) as pdf:
                        for p in pdf.pages:
                            seen[page] = _grid(p)
                except Exception as e:  # noqa: BLE001 - no second reading: the value stays with a person
                    log.warning("second reader could not read page %s: %s", page, type(e).__name__)
        return seen[page]

    return on


def _grid(page) -> Grid:
    """Every ruled cell of the page's tables (some files draw the heading and each row as separate
    tables), then the words that no ruled cell holds, each as a cell of its own: some tables rule
    only their heading."""
    words = [((w["x0"], w["top"], w["x1"], w["bottom"]), w["text"])
             for w in page.extract_words(x_tolerance=1.5, y_tolerance=1)]
    boxes = {tuple(b) for t in page.find_tables() for b in t.cells if b[2] - b[0] >= 1 and b[3] - b[1] >= 1}
    out, held = [], set()
    for box in boxes:
        inside = [i for i, (b, _) in enumerate(words) if _holds(box, b)]
        held.update(inside)
        if inside:
            inside.sort(key=lambda i: (round(words[i][0][3]), words[i][0][0]))
            out.append(GridCell(box, " ".join(words[i][1] for i in inside)))
    out += [GridCell(b, t, ruled=False) for i, (b, t) in enumerate(words) if i not in held]
    return Grid(out, words)


def _holds(outer: BBox, inner: BBox) -> bool:
    x, y = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= x <= outer[2] and outer[1] <= y <= outer[3]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


_FIGURE = re.compile(r"[(\-₹ ]*[\d,]+\.?\d*[)%*^#x ]*|\[●\]|N\.?A\.?[\d*^#]*|-|–")


def _cell_at(grid: Grid, box: BBox) -> GridCell | None:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    hits = [c for c in grid.cells if c.bbox[0] <= x <= c.bbox[2] and c.bbox[1] <= y <= c.bbox[3]]
    return min(hits, key=lambda c: (c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1])) if hits else None


def _above(grid: Grid, cell: GridCell) -> str:
    """The heading over a cell: the nearest block of ruled text cells above it in its own column,
    past any figures between. A cell across most of the page ("Listed peers") heads no column."""
    x = (cell.bbox[0] + cell.bbox[2]) / 2
    width = max(c.bbox[2] for c in grid.cells) - min(c.bbox[0] for c in grid.cells)
    column = sorted((c for c in grid.cells if c.ruled and c.bbox[0] <= x <= c.bbox[2] and c.bbox[3] <= cell.bbox[1] + 1
                     and c.bbox[2] - c.bbox[0] < 0.5 * width and c.text.strip()), key=lambda c: -c.bbox[3])
    block: list[GridCell] = []
    for c in column:
        if _FIGURE.fullmatch(c.text.strip()):
            if block:
                break
            continue
        if block and min(b.bbox[1] for b in block) - c.bbox[3] > 30:
            break
        block.append(c)
    return " ".join(" ".join(c.text for c in reversed(block)).split())


def _row_label(grid: Grid, cell: GridCell) -> str:
    """The first words to the left on the cell's own line, skipping a serial number: a ruled cell's
    text, or the run of loose words in the first column."""
    y = (cell.bbox[1] + cell.bbox[3]) / 2
    left = sorted((c for c in grid.cells if c.bbox[1] <= y <= c.bbox[3] and c.bbox[2] <= cell.bbox[0] + 1),
                  key=lambda c: c.bbox[0])
    first = next((i for i, c in enumerate(left) if re.search(r"[A-Za-z]{3}", c.text)), None)
    if first is None:
        # The name wraps above and below the line its figures stand on.
        edge = min((c.bbox[0] for c in left), default=cell.bbox[0])
        near = sorted((c for c in grid.cells if not c.ruled and c.bbox[2] <= edge
                       and abs((c.bbox[1] + c.bbox[3]) / 2 - y) <= 8), key=lambda c: (round(c.bbox[1]), c.bbox[0]))
        return " ".join(c.text for c in near)
    if left[first].ruled:
        return " ".join(left[first].text.split())
    run = [left[first]]
    for c in left[first + 1:]:
        if c.ruled or c.bbox[0] - run[-1].bbox[2] > 6:
            break
        run.append(c)
    return " ".join(c.text for c in run)


def _peer_column(heading: str) -> str | None:
    """The one column a heading names, or None when it is not clear."""
    text, tight = heading.lower(), re.sub(r"\s+", "", heading.lower())
    keys = [k for k, pattern, _ in PEER_COLUMNS
            if re.search(pattern, text) or re.search(pattern.replace(" ", ""), tight)]
    if "pe" in keys and "price" in keys:  # "Price / earnings ratio"
        keys.remove("price")
    if "face_value" in keys and "price" in keys:
        return None
    return keys[0] if len(keys) == 1 else None


def _same_token(text: str, printed: str) -> bool:
    ours, theirs = (re.sub(r"[^\d.(-]", "", t).rstrip(".") for t in (text, printed))
    return ours == theirs and any(c.isdigit() for c in text)


# Rows of the small tables in Basis for Offer Price that carry no period.
_ONE_FIGURE = {"peer_pe_highest": ("highest", r"p ?/ ?e|price"), "peer_pe_lowest": ("lowest", r"p ?/ ?e|price"),
               "peer_average_pe": (r"(?:industry )?average", r"p ?/ ?e|price"),
               "weighted_average_eps_basic": (r"weighted average", r"basic"),
               "weighted_average_eps_diluted": (r"weighted average", r"diluted"),
               "weighted_average_ronw": (r"weighted average", r"ronw|return on net ?worth")}


def _names_row(label: str, name: str, others: Sequence[str]) -> bool:
    words = _words(label) - _COMMON
    return bool(words) and words <= _words(name) and not any(words <= _words(o) for o in others)


def _row_period(label: str) -> str | None:
    text = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)? ([A-Z][a-z]{2,8}),? (\d{4})\b", r"\2 \1, \3", " ".join(label.split()))
    if m := _DATE_ROW.match(text):
        return _period(m.group("month"), m.group("year"))
    m = _FISCAL_ROW.match(text)
    return f"FY{int(m.group('year')) % 100:02d}" if m else None


def _heading_period(heading: str) -> str | None:
    """The one period a column heading names."""
    found = {_period(m, y) for m, y in re.findall(r"([A-Z][a-z]{2,8})\s+\d{1,2},?\s+(\d{4})", heading)}
    day_first = r"\d{1,2}(?:st|nd|rd|th)?\s+([A-Z][a-z]{2,8}),?\s+(\d{4})"
    found |= {_period(m, y) for m, y in re.findall(day_first, heading)}
    found |= {f"FY{int(y) % 100:02d}" for y in re.findall(r"(?:Fiscal|FY|Financial Year)\s*(\d{4})\b(?!\s*-)", heading)}
    found |= {f"FY{int(y) % 100:02d}" for y in re.findall(r"\b\d{4}\s*-\s*(\d{2,4})\b", heading)}
    found.discard(None)
    return found.pop() if len(found) == 1 else None


def confirm_with_second_reader(results: Sequence[FieldResult], specs: Sequence[FieldSpec], basis: BasisTables | None,
                               tables: Callable[[int], Grid]) -> int:
    by_id = {s.id: s for s in specs}
    names = {p.index: p.name for p in basis.peers if not p.is_issuer} if basis else {}
    done = 0
    for r in results:
        spec = by_id.get(r.field)
        if (spec is None or spec.criticality == "critical" or r.value is None or r.confidence is not Confidence.AMBER
                or SINGLE not in r.checks_failed or r.ocr or not r.sources):
            continue
        src = r.sources[0]
        peer = _PEER_FIELD.match(r.field)
        one = _ONE_FIGURE.get(r.field) if r.period is None else None
        dated = r.period and (spec.kind == "table" or r.field in {f for f, _, _ in DATE_COLUMNS})
        if not (peer or one or dated):
            continue
        grid = tables(src.page)
        cell = _cell_at(grid, src.bbox)
        if cell is None:
            continue
        if peer and peer["key"] in ("name", "basis"):
            ok = _squash(cell.text) == _squash(src.printed)
        elif not any(_holds(src.bbox, box) and _same_token(text, src.printed) for box, text in grid.words):
            continue
        elif one:
            ok = (re.match(one[0], _row_label(grid, cell), re.I) is not None
                  and re.search(one[1], _above(grid, cell), re.I) is not None)
        elif peer:
            index = int(peer["index"])
            ok = (_peer_column(_above(grid, cell)) == peer["key"] and index in names
                  and _names_row(_row_label(grid, cell), names[index], [n for i, n in names.items() if i != index]))
        elif spec.kind == "table":
            label = clean_label(_row_label(grid, cell))
            ok = bool(spec.label and spec.label.match(label)) and _heading_period(_above(grid, cell)) == r.period
        else:
            pattern = next(p for f, p, _ in DATE_COLUMNS if f == r.field)
            ok = (re.search(pattern, _above(grid, cell), re.I) is not None
                  and _row_period(_row_label(grid, cell)) == r.period)
        if ok:
            r.checks_failed.remove(SINGLE)
            r.checks_passed.append(f"{_PASSED} {src.page}")
            settle_reading(r)
            done += 1
    return done
