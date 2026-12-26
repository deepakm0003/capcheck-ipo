"""Reader for the tables in an anchor investor allocation letter.

The letter the issuer sends the exchanges after the anchor book closes prints one row per
anchor investor: serial, name (wrapped over several lines), shares allocated, share of the
anchor portion, allocation price and amount. The table breaks across pages and the column
titles are repeated on every page. The same letter then repeats the rows allocated to
domestic mutual fund schemes and to life insurers in two smaller tables.

Everything here is geometry and arithmetic. Each cell keeps the page and box it was printed
in, every row is checked (amount = shares x price, share of the book, serials in order,
sums against the printed TOTAL) and an investor's category is read only from the letter's
own sub-tables, never inferred from its name:

  domestic_mutual_fund  the name is listed in the table headed "Name of the Mutual Fund scheme"
  life_insurer          the name is listed in the table headed "Name of the Life Insurance Company"
  unclassified          the letter lists the name in neither sub-table
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from capcheck.domain.numbers import NumberParseError, Unit, parse_number
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.candidates import Candidate, FieldSpec, _candidate_id, compact_key
from capcheck.extract.verify import FieldResult
from capcheck.pdf.model import BBox, Page, Word
from capcheck.pdf.tables import group_rows

ROW_FIELD = re.compile(r"^anchor_investor_(?P<serial>\d{3})_(?P<cell>name|shares|pct|price|amount|category)$")

CATEGORY_RULES = {
    "domestic_mutual_fund": "listed in the letter's table headed 'Name of the Mutual Fund scheme'",
    "life_insurer": "listed in the letter's table headed 'Name of the Life Insurance Company'",
    "unclassified": "listed in neither sub-table of the letter (nothing is inferred from the name)",
}

# Words the column titles are made of (case-sensitive: investor names are printed in capitals).
_HEADER_WORDS = {
    "S.", "No.", "Name", "of", "the", "Anchor", "Investor", "Investors", "Equity", "Shares", "Allocated",
    "allocated", "as", "a", "%", "Portion", "Bid", "Price", "/", "Allocation", "(₹", "per", "Share)", "Total",
    "Amount", "amount", "at", "(₹)", "Mutual", "Fund", "scheme", "Life", "Insurance", "Company", "and",
    "Pension", "Funds", "Sr.", "Sl.", "Bidder", "Bidders", "(Rs.", "(Rs.)", "Rs.",
}
_SERIAL = re.compile(r"^\d{1,3}\.?$")
_TABLE_KINDS = (("mutual_fund", "Mutual Fund"), ("life_insurer", "Life Insurance"), ("anchor", "Anchor Investor"))
_TABLE_TITLES = {"anchor": "Name of the Anchor Investor", "mutual_fund": "Name of the Mutual Fund scheme",
                 "life_insurer": "Name of the Life Insurance Company"}
_CELLS = ("shares", "pct", "price", "amount")
_UNITS = {"name": Unit.TEXT, "shares": Unit.COUNT, "pct": Unit.PERCENT, "price": Unit.RUPEE, "amount": Unit.RUPEE,
          "category": Unit.TEXT}
_KINDS = {"name": "text", "shares": "count", "pct": "percent", "price": "rupee", "amount": "rupee",
          "category": "text"}
_TOTAL_FIELDS = {"anchor": "anchor", "mutual_fund": "anchor_mf", "life_insurer": "anchor_insurer"}


@dataclass(frozen=True)
class Cell:
    printed: str
    value: Decimal
    bbox: BBox


@dataclass
class AnchorRow:
    table: str
    serial: int  # 0 for the TOTAL row
    page: int
    name: str
    name_bbox: BBox
    quote: str
    cells: dict[str, Cell] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def get(self, cell: str) -> Decimal | None:
        c = self.cells.get(cell)
        return c.value if c else None


@dataclass
class AnchorTable:
    kind: str
    pages: list[int] = field(default_factory=list)
    rows: list[AnchorRow] = field(default_factory=list)
    total: AnchorRow | None = None
    closed: bool = False

    @property
    def title(self) -> str:
        return _TABLE_TITLES[self.kind]


# --- geometry -----------------------------------------------------------------------------

def _mid(w: Word) -> float:
    return (w.bbox[1] + w.bbox[3]) / 2


def _union(words: Sequence[Word]) -> BBox:
    return (min(w.bbox[0] for w in words), min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words), max(w.bbox[3] for w in words))


def _is_header(line: Sequence[Word]) -> bool:
    return all(w.text in _HEADER_WORDS for w in line)


def _number(text: str) -> Decimal | None:
    try:
        return parse_number(text)
    except NumberParseError:
        return None


@dataclass
class _Geometry:
    """Column edges read from the repeated column titles: where the name column starts (the
    serial column is left of it) and where the first numeric column starts (numbers are only
    read right of it, because a name may itself contain digits)."""

    name_x0: float
    serial_x1: float  # right edge of the serial column's title ("S. No.")
    name_right: float
    kind: str


def _geometry(header: Sequence[Word]) -> _Geometry | None:
    names = [w for w in header if w.text == "Name"]
    if not names:
        return None
    name = min(names, key=lambda w: w.bbox[0])
    # Columns: the x-extents of the title words, merged where they overlap or nearly touch.
    columns: list[list[float]] = []
    for x0, x1 in sorted((w.bbox[0], w.bbox[2]) for w in header):
        if columns and x0 <= columns[-1][1] + 7:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    title = next(c for c in columns if c[0] <= name.bbox[0] <= c[1])
    before = [c for c in columns if c[1] < title[0]]
    following = [c for c in columns if c[0] > title[1]]
    text = " ".join(w.text for w in sorted(header, key=lambda w: (_mid(w), w.bbox[0])))
    kind = next((k for k, phrase in _TABLE_KINDS if phrase in text), None)
    if kind is None or not following:
        return None
    return _Geometry(name_x0=name.bbox[0], serial_x1=before[-1][1] if before else name.bbox[0] - 30,
                     name_right=following[0][0], kind=kind)


def _numeric_cells(line: Sequence[Word], geometry: _Geometry) -> list[Word]:
    """The trailing numbers of a row, in the numeric columns."""
    cells: list[Word] = []
    for w in reversed(line):
        if w.bbox[0] < geometry.name_right - 5 or _number(w.text) is None:
            break
        cells.append(w)
    cells.reverse()
    return cells


def _serial(line: Sequence[Word], geometry: _Geometry) -> int | None:
    w = line[0]
    if _SERIAL.match(w.text) and w.bbox[2] < geometry.name_x0:
        return int(w.text.rstrip("."))
    return None


# --- reading ------------------------------------------------------------------------------

def read_anchor_tables(pages: Sequence[Page]) -> list[AnchorTable]:
    """Every table of the letter whose column titles name the anchor investors, the mutual fund
    schemes or the life insurers, with its rows and its TOTAL row."""
    tables: list[AnchorTable] = []
    current: AnchorTable | None = None
    for page in pages:
        lines = group_rows(list(page.words))
        header: list[Word] = []
        geometry: _Geometry | None = None
        page_rows: list[tuple[AnchorRow, float]] = []  # rows with their serial line's y
        loose: list[tuple[float, list[Word]]] = []  # name continuation lines on this page
        for line in lines:
            if _is_header(line):
                if geometry is not None and page_rows:
                    _attach_names(page_rows, loose, geometry)
                    page_rows, loose = [], []
                header += line
                geometry = _geometry(header)
                if geometry is not None:
                    if current is None or current.closed or current.kind != geometry.kind:
                        current = AnchorTable(kind=geometry.kind)
                        tables.append(current)
                    if page.number not in current.pages:
                        current.pages.append(page.number)
                continue
            if geometry is None or current is None or current.closed:
                continue  # letter text before the first table or between tables
            header = []
            numbers = _numeric_cells(line, geometry)
            serial = _serial(line, geometry)
            if serial is not None and numbers:
                row = AnchorRow(current.kind, serial, page.number, "", line[0].bbox, "")
                _fill(row, line[1: len(line) - len(numbers)], numbers)
                current.rows.append(row)
                page_rows.append((row, _mid(line[0])))
            elif numbers and any(w.text.upper() == "TOTAL" for w in line):
                row = AnchorRow(current.kind, 0, page.number, "TOTAL", line[0].bbox, "")
                _fill(row, [w for w in line[: len(line) - len(numbers)] if w.text.upper() != "TOTAL"], numbers,
                      total=True)
                current.total = row
                current.closed = True
                _attach_names(page_rows, loose, geometry)
                page_rows, loose = [], []
            elif not numbers:
                words = [w for w in line if w.bbox[0] > geometry.serial_x1 and w.bbox[2] <= geometry.name_right + 2]
                if words:
                    loose.append((_mid(line[0]), words))
        if geometry is not None and page_rows:
            _attach_names(page_rows, loose, geometry)
    for t in tables:
        _check_table(t)
    return tables


def _fill(row: AnchorRow, name_words: Sequence[Word], numbers: Sequence[Word], total: bool = False) -> None:
    row.name_words = list(name_words)  # type: ignore[attr-defined]
    values = [(w, _number(w.text)) for w in numbers]
    pct = [(w, v) for w, v in values if w.text.endswith("%")]
    others = [(w, v) for w, v in values if not w.text.endswith("%")]
    if len(pct) > 1 or len(others) not in {2, 3}:
        row.problems.append(f"row: {len(numbers)} numbers printed where 3 or 4 were expected")
        return
    if len(others) == 3:
        order = ("shares", "price", "amount")
    else:
        order = ("shares", "amount")  # the TOTAL row prints no price
        if not total:
            row.problems.append("row: no price printed")
    for name, (w, v) in zip(order, others, strict=True):
        row.cells[name] = Cell(w.text, v, w.bbox)
    if pct:
        w, v = pct[0]
        row.cells["pct"] = Cell(w.text, v, w.bbox)
    elif not total:
        row.problems.append("row: no percentage printed")


def _attach_names(page_rows: list[tuple[AnchorRow, float]], loose: list[tuple[float, list[Word]]],
                  geometry: _Geometry) -> None:
    """A wrapped name is centred on its serial: each continuation line belongs to the nearest row."""
    for y, words in loose:
        row, _ = min(page_rows, key=lambda r: abs(r[1] - y))
        row.name_words += words  # type: ignore[attr-defined]
    for row, _ in page_rows:
        words = sorted(row.name_words, key=lambda w: (round(_mid(w), 1), w.bbox[0]))  # type: ignore[attr-defined]
        if not words:
            row.problems.append("name: no name printed next to the serial")
            continue
        row.name = " ".join(w.text for w in words)
        row.name_bbox = _union(words)
        cells = " ".join(c.printed for c in row.cells.values())
        row.quote = f"{row.serial}. {row.name} {cells}".strip()


# --- checks -------------------------------------------------------------------------------

def _check_table(t: AnchorTable) -> None:
    serials = [r.serial for r in t.rows]
    if serials != list(range(1, len(serials) + 1)):
        for r in t.rows:
            r.problems.append(f"serials: printed order is {serials[:6]}..., not 1, 2, 3, ...")
    if t.total is None:
        for r in t.rows:
            r.problems.append("total: the table has no TOTAL row to check the sum against")


def row_sum(t: AnchorTable, cell: str) -> Decimal | None:
    values = [r.get(cell) for r in t.rows]
    return None if any(v is None for v in values) else sum(values, Decimal(0))


# --- candidates and verification -----------------------------------------------------------

def row_field(serial: int, cell: str) -> str:
    return f"anchor_investor_{serial:03d}_{cell}"


def _candidate(fid: str, value: Decimal | str, unit: Unit, printed: str, page: int, bbox: BBox, quote: str,
               label: str) -> Candidate:
    return Candidate(id=_candidate_id(fid, page, bbox, None), field=fid, period=None, value=value,
                     placeholder=False, unit=unit, printed=printed, page=page, bbox=bbox, quote=quote[:300],
                     section="ANCHOR ALLOCATION LETTER", label=label)


def _row_candidates(row: AnchorRow, serial: int, label: str) -> list[Candidate]:
    out = [_candidate(row_field(serial, "name"), row.name, Unit.TEXT, row.name, row.page, row.name_bbox,
                      row.quote, label)]
    for cell in _CELLS:
        c = row.cells.get(cell)
        if c is not None:
            out.append(_candidate(row_field(serial, cell), c.value, _UNITS[cell], c.printed, row.page, c.bbox,
                                  row.quote, label))
    return out


def _total_candidates(t: AnchorTable) -> list[Candidate]:
    if t.total is None:
        return []
    prefix = _TOTAL_FIELDS[t.kind]
    out = []
    for cell, suffix in (("shares", "shares_allocated" if t.kind == "anchor" else "shares"),
                         ("pct", "pct"), ("amount", "total_amount" if t.kind == "anchor" else "amount")):
        c = t.total.cells.get(cell)
        if c is None or (t.kind == "anchor" and cell == "pct"):
            continue
        out.append(_candidate(f"{prefix}_{suffix}", c.value, _UNITS[cell], c.printed, t.total.page, c.bbox,
                              t.total.quote or f"TOTAL {c.printed}", f"TOTAL row of the table '{t.title}'"))
    return out


def table_candidates(tables: Sequence[AnchorTable]) -> tuple[list[FieldSpec], list[FieldSpec],
                                                              dict[str, list[Candidate]]]:
    """Per-investor fields from the main table; the sub-tables add a second printing of the same
    row (so a row repeated there can be GREEN) and the TOTAL rows add to the summary fields.
    Returns the row specs (verified like any other field), the category specs (filled by
    category_results after verification) and the candidates."""
    main = next((t for t in tables if t.kind == "anchor"), None)
    specs: list[FieldSpec] = []
    category_specs: list[FieldSpec] = []
    cands: dict[str, list[Candidate]] = {}
    if main is None:
        return specs, category_specs, cands
    by_name = {compact_key(r.name): r.serial for r in main.rows}
    for row in main.rows:
        for cell in ("name", *_CELLS):
            specs.append(FieldSpec(id=row_field(row.serial, cell), kind="text", unit=_KINDS[cell],
                                   criticality="non_critical", sections=()))
        category_specs.append(FieldSpec(id=row_field(row.serial, "category"), kind="text", unit="text",
                                        criticality="non_critical", sections=()))
        for c in _row_candidates(row, row.serial, f"row {row.serial} of the table '{main.title}'"):
            cands.setdefault(c.field, []).append(c)
    for t in tables:
        if t.kind == "anchor":
            continue
        for row in t.rows:
            serial = by_name.get(compact_key(row.name))
            if serial is None:
                continue  # reported by category_results as a sub-table row not in the main table
            for c in _row_candidates(row, serial, f"row {row.serial} of the table '{t.title}'"):
                cands.setdefault(c.field, []).append(c)
    for t in tables:
        for c in _total_candidates(t):
            cands.setdefault(c.field, []).append(c)
    return specs, category_specs, cands


def _quantize(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def apply_row_checks(results: list[FieldResult], tables: Sequence[AnchorTable]) -> None:
    """Row arithmetic and table sums. A row whose amount equals shares x price and whose share of
    the book is right has three independently printed figures agreeing: that confirms them."""
    by_key = {r.field: r for r in results if r.period is None}
    main = next((t for t in tables if t.kind == "anchor"), None)
    if main is None:
        return
    total_shares = main.total.get("shares") if main.total else None
    main_names = {compact_key(r.name) for r in main.rows}
    for row in main.rows:
        fields = {cell: by_key.get(row_field(row.serial, cell)) for cell in ("name", *_CELLS)}
        for problem in row.problems:
            for r in fields.values():
                if r is not None:
                    _fail(r, problem)
        shares, price, amount, pct = (row.get(c) for c in ("shares", "price", "amount", "pct"))
        if None not in (shares, price, amount):
            ok = shares * price == amount
            detail = f"{shares} x {price} = {shares * price} vs printed {amount}"
            for cell in ("shares", "price", "amount"):
                _record(fields[cell], "amount = shares x allocation price", ok, detail)
        if None not in (shares, pct) and total_shares:
            computed = _quantize(shares / total_shares * 100, 2)
            ok = abs(computed - pct) <= Decimal("0.01")
            _record(fields["pct"], "share of the anchor book = shares / total shares x 100", ok,
                    f"computed {computed}% vs printed {pct}%")
    # A name is copied from the letter's own text, on the line of a row whose figures check. When
    # the rows run 1, 2, 3 ... and add up to the printed TOTAL, no row is lost, split or merged.
    if whole(main):
        for row in main.rows:
            name, figures = by_key.get(row_field(row.serial, "name")), by_key.get(row_field(row.serial, "shares"))
            if name is not None and figures is not None and figures.confidence is Confidence.GREEN:
                _record(name, "name on the line of a row whose figures check, in a table that adds up to its TOTAL",
                        True, "")
    # Summary figures the letter prints in its sentences, checked against the tables.
    total_amount, price = by_key.get("anchor_total_amount"), by_key.get("anchor_allocation_price")
    shares_total = by_key.get("anchor_shares_allocated")
    if all(r is not None and isinstance(r.value, Decimal) for r in (total_amount, price, shares_total)):
        computed = shares_total.value * price.value
        ok = computed == total_amount.value
        for r in (total_amount, price, shares_total):
            _record(r, "total amount = shares allocated x allocation price", ok,
                    f"{shares_total.value} x {price.value} = {computed} vs printed {total_amount.value}")
    for t in tables:
        if t.kind == "anchor":
            continue
        r = by_key.get(f"{_TOTAL_FIELDS[t.kind]}_schemes")
        if r is not None and isinstance(r.value, Decimal):
            _record(r, f"schemes stated = rows of the table '{t.title}'", r.value == len(t.rows),
                    f"{len(t.rows)} rows vs stated {r.value}")
    for t in tables:
        if t.total is None:
            continue
        prefix = _TOTAL_FIELDS[t.kind]
        for cell, suffix in (("shares", "shares_allocated" if t.kind == "anchor" else "shares"),
                             ("amount", "total_amount" if t.kind == "anchor" else "amount")):
            printed, total = t.total.get(cell), row_sum(t, cell)
            r = by_key.get(f"{prefix}_{suffix}")
            if printed is None or total is None or r is None:
                continue
            ok = printed == total
            _record(r, f"TOTAL = sum of the {len(t.rows)} rows of the table '{t.title}'", ok,
                    f"rows sum to {total} vs printed {printed}")
            if not ok:
                for row in t.rows:
                    f = by_key.get(row_field(row.serial, cell)) if t.kind == "anchor" else None
                    if f is not None:
                        _fail(f, f"table: rows sum to {total}, not the printed TOTAL {printed}")
        if t.kind != "anchor":
            for row in t.rows:
                if compact_key(row.name) not in main_names:
                    r = by_key.get(f"{prefix}_shares")
                    if r is not None:
                        _fail(r, f"sub-table: '{row.name}' (row {row.serial}) is not a name in the main table")


def whole(t: AnchorTable) -> bool:
    """Every row read: serials without a gap, no row problem, and the shares adding up to TOTAL."""
    printed = t.total.get("shares") if t.total else None
    return (bool(t.rows) and [r.serial for r in t.rows] == list(range(1, len(t.rows) + 1))
            and not any(r.problems for r in t.rows) and printed is not None and row_sum(t, "shares") == printed)


def category_results(tables: Sequence[AnchorTable]) -> list[FieldResult]:
    """One category per investor, cited to the sub-table row that lists the same name."""
    main = next((t for t in tables if t.kind == "anchor"), None)
    if main is None:
        return []
    listed: dict[str, tuple[str, AnchorRow, AnchorTable]] = {}
    for t in tables:
        if t.kind == "anchor":
            continue
        category = "domestic_mutual_fund" if t.kind == "mutual_fund" else "life_insurer"
        for row in t.rows:
            listed.setdefault(compact_key(row.name), (category, row, t))
    names = {compact_key(r.name) for r in main.rows}
    subs = [t for t in tables if t.kind != "anchor"]
    complete = bool(subs) and all(whole(t) for t in tables) and all(k in names for k in listed)
    out = []
    for row in main.rows:
        fid = row_field(row.serial, "category")
        if compact_key(row.name) in listed:
            category, sub, t = listed[compact_key(row.name)]
            c = _candidate(fid, category, Unit.TEXT, sub.name, sub.page, sub.name_bbox, sub.quote,
                           f"row {sub.serial} of the table '{t.title}'")
            out.append(FieldResult(fid, None, category, Unit.TEXT, Confidence.GREEN, ValidationStatus.VERIFIED, [c],
                                   [f"classification: {CATEGORY_RULES[category]} (page {sub.page}, row {sub.serial})"],
                                   [], None))
        else:
            c = _candidate(fid, "unclassified", Unit.TEXT, row.name, row.page, row.name_bbox, row.quote,
                           f"row {row.serial} of the table '{main.title}'")
            # That the letter leaves an investor out of its category tables is itself a fact, once
            # every table is known to be read in full.
            sure = complete and compact_key(row.name) not in listed
            rule = f"classification: {CATEGORY_RULES['unclassified']}"
            out.append(FieldResult(fid, None, "unclassified", Unit.TEXT,
                                   Confidence.GREEN if sure else Confidence.AMBER,
                                   ValidationStatus.VERIFIED if sure else ValidationStatus.NEEDS_REVIEW, [c],
                                   [f"{rule}; every table adds up to its TOTAL"] if sure else [],
                                   [] if sure else [rule],
                                   "The letter does not state this investor's category; a person may set it."))
    return out


def _record(r: FieldResult | None, name: str, ok: bool, detail: str) -> None:
    if r is None or r.confidence is Confidence.RED:
        return
    if ok:
        r.checks_passed.append(f"identity: {name}")
        if r.confidence is Confidence.AMBER and r.checks_failed == ["agreement: single location only"]:
            r.checks_failed = []
            r.confidence, r.status = Confidence.GREEN, ValidationStatus.VERIFIED
    else:
        _fail(r, f"identity: {name} ({detail})")


def _fail(r: FieldResult, message: str) -> None:
    if r.confidence is Confidence.RED:
        return
    if message not in r.checks_failed:
        r.checks_failed.append(message)
    if r.confidence is Confidence.GREEN:
        r.confidence, r.status = Confidence.AMBER, ValidationStatus.NEEDS_REVIEW
