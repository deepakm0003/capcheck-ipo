"""Rules extractor: finds every candidate value for each field, with its exact location.

A candidate is a value as printed on a page plus everything needed to check it: page,
bounding box, the printed token, the row or sentence it came from, the section, the period
and the unit. The extractor never picks a winner; verification (and, optionally, the LLM
choosing between candidate IDs) does that downstream.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from capcheck.domain.dates import DateParseError, parse_date
from capcheck.domain.numbers import NumberParseError, Unit, detect_unit, parse_number
from capcheck.pdf.model import BBox, Page, Word
from capcheck.pdf.sections import SectionMap
from capcheck.pdf.tables import PLACEHOLDER, Row, Table, group_rows, read_table

_UNIT_KINDS = {"money", "percent", "rupee", "count", "multiple", "date", "text"}
_LABEL_NOISE = [
    re.compile(r"^\s*(?:\d{1,2}\.?|[a-z]\)|[A-Z]\))\s+"),  # serial numbers: "7", "1.", "A)"
    re.compile(r"^\s*[A-Ha-h](?:\.\s+(?=[A-Za-z])|\s+(?=[A-Z][a-z]))"),  # "G Profit after tax", "a. Share Capital"
    re.compile(r"^\s*[IVX]{1,5}\.\s+"),  # roman serial numbers: "IX. Restated profit for the year"
    re.compile(r"^\s*[IVX]{1,5}\s+(?=[A-Z][a-z])"),  # with no full stop: "VII Profit after tax"
    re.compile(r"^\s*[ivx]{1,5}\.\s*(?=[A-Z])"),  # the same in lower case: "i. Borrowings", "ii.Other ..."
    re.compile(r"^\s*\([IVX]{1,5}\)\s*(?=[A-Z][a-z])"),  # the row's own number first: "(IX) Profit before tax"
    re.compile(r"^\s*\((?:[a-h]|[a-h]?[ivx]{1,4}) ?\)\s*"),  # list markers: "(a) ", "(ii) ", "(bi) ", "(i)Total"
    re.compile(r"\(\s*\d{1,2}\s*(?:\)|$)"),  # footnote markers: "PAT(7)"; "employed(19" cut at the line end
    # roman-numeral working in a statement row: "Total Revenue (I + II)", "Profit before tax
    # (V - VI = VII)"; or the row's own number after its name: "Total income (I)"
    re.compile(r"\s*\(\s*[IVX]{1,5}(?:\s*[+\-–=]\s*[IVX]{1,5})+\s*\)"),
    # the working outside the brackets: "Profit before tax (I) - (II)"
    re.compile(r"\s*\(\s*(?:[IVX]{1,5}|\d{1,2})\s*\)(?:\s*[+\-–]\s*\(\s*(?:[IVX]{1,5}|\d{1,2})\s*\))+\s*$"),
    re.compile(r"\s*\(\s*[IVX]{1,5}\s*\)\s*$"),
    # a note printed under the last row, read into its name: "ROE % *Not annualised Notes:"
    re.compile(r"\s*[*^#]+\s*(?:not annuali[sz]ed|annuali[sz]ed|notes?\b).*$", re.I),
    # the same working in arabic numerals: "Total assets (1+2)", "Total equity and liabilities (1+2=3)"
    re.compile(r"\s*\(\s*\d{1,2}(?:\s*[+\-–=]\s*\d{1,2})+\s*\)"),
    # the same with letters: "Total income (A)", "Total assets (A)+(B)", "Profit before tax
    # (E)=(C)+(D)", "Total Assets (A+B)"
    re.compile(r"\s*\(\s*[A-Z]\s*\)(?:\s*[+\-–=]\s*\(?\s*[A-Z]\s*\)?)*\s*$"),
    re.compile(r"\s*\(\s*[A-Z](?:\s*[+\-–=]\s*[A-Z])+\s*\)\s*$"),
    # a KPI table's unit and GAAP columns inside the name: "EBITDA % NON-GAAP margin" -> "EBITDA margin"
    re.compile(r"\s+(?:(?:₹|rs\.?|inr)\s*(?:million|crore|lakh)s?|%|times|days|number)?\s*(?:NON-GAAP|GAAP|Operational)\b",
               re.I),
    # a unit in brackets after the name: "EBITDA (₹ in million)", "EBITDA margin (%)", "(in ₹ million)"
    re.compile(r"\s*\((?:in\s+)?(?:₹|rs\.?|inr)?\s*(?:in\s+)?(?:(?:million|crore|lakh)s?|mn|%)\)\s*$", re.I),
    # unit column: "EBITDA ₹ million", "EBITDA ₹ in million", "EBITDA ₹ (in million)"
    re.compile(r"\s+(?:(?:₹|rs\.?|inr)\s*(?:\(?\s*(?:in\s+)?(?:million|crore|lakh)s?\s*\)?)?|%|times|no of days)\s*$",
               re.I),
    # an annexure column: "Revenue from operation N", "Tax expense for current year AD"
    re.compile(r"(?<=[a-z)])\s+[A-Z]{1,2}$"),
    re.compile(r"(?<=[a-z)])\s+[A-Z]\.\s?\d{1,2}$"),  # a note code: "Finance costs B.6"
    re.compile(r"(?<=[a-z)])\s+[IVX]{1,4}-\d{1,2}$"),  # an annexure and note number: "Other income II-2"
    re.compile(r"(?<=[a-z)])\s+(?=[IVX]{2})[IVXL]{2,7}$"),  # an annexure number: "Finance costs XXVII"
    re.compile(r"(?<=[a-z]{2})\d{1,2}$|(?<=[A-Z]{3})\d{1,2}$"),  # footnote glued to the name: "EBITDA1", "Equity11"
    re.compile(r"\s+\d{1,2}[A-Z]?(?:\.\d{1,2})*(?:\s*\([a-z]\))?\s*$"),  # note column: "12", "12A", "9.3.2", "20(a)"
]


@dataclass(frozen=True)
class FieldSpec:
    id: str
    kind: str  # table | text
    unit: str
    criticality: str
    sections: tuple[str, ...]
    label: re.Pattern[str] | None = None
    patterns: tuple[re.Pattern[str], ...] = ()
    unit_from: re.Pattern[str] | None = None  # caption on the page that states the money unit
    cell: int | None = None  # kind "row": which value in the row (0 = first, -1 = last)
    cover: bool = False
    front_pages: int = 0  # search the first N physical pages (cover pages continue past page 1)
    whole_line: bool = False  # match each printed line on its own (a value that runs to the end of its line)
    primary_source: str | None = None
    note: str | None = None
    # Statements that the value is nil ("The Offer comprises of an Offer for Sale": no fresh
    # issue). The field is 0, cited at the statement; never assumed when nothing is stated.
    zero_when: tuple[re.Pattern[str], ...] = ()
    # A line read only so a check can use it (a total printed twice, an extra equity line). It is
    # stored when found; when the document does not print it, nothing is reported as missing.
    supporting: bool = False
    # A match counts only under the right heading: among the headings that match `heading` or
    # `not_heading` in the text before it, the nearest must be a `heading` one (a P/E list is not
    # the P/B list printed just below it with the same Highest / Lowest / Average words).
    heading: re.Pattern[str] | None = None
    not_heading: re.Pattern[str] | None = None
    # A match is skipped when the text just before it ends like this: columns printed side by side
    # read line by line as "... 50% of the Offer Not less than 15% of the Offer or Not less than 35%
    # of the Offer ...", where the words that follow belong to another column.
    not_after: re.Pattern[str] | None = None
    front_first: bool = False  # found on the front pages: the chapters inside are not searched
    fallback: tuple[re.Pattern[str], ...] = ()  # tried on the front pages when no other pattern finds the field


@dataclass(frozen=True)
class Candidate:
    id: str  # stable short ID; the LLM may only answer with one of these
    field: str
    period: str | None
    value: Decimal | str | None  # None = not disclosed (see placeholder); a printed dash is nil = 0
    # Dates are ISO strings (unit date); names are the text as printed (unit text).
    placeholder: bool  # printed as [●]: not disclosed in this document
    unit: Unit | None
    printed: str  # the value exactly as printed
    page: int
    bbox: BBox
    quote: str  # the whole row or sentence the token sits in
    section: str
    label: str
    foots: bool = False  # its side of the balance sheet adds up to the printed total
    stated_zero: bool = False  # printed is a statement that the amount is nil; value is 0


def _flexible_spaces(pattern: str) -> str:
    """A space in a spec pattern matches any run of whitespace (PDF text spacing varies); " ?" any or none."""
    return re.sub(r"(?<!\\) ", r"\\s+", re.sub(r"(?<!\\) \?", r"\\s*", pattern))


SPEC_FILES = {
    "rhp": "fields_v1.yaml", "drhp": "fields_v1.yaml", "price_band_ad": "price_band_ad_v1.yaml",
    "anchor_letter": "anchor_letter_v1.yaml",  # the issuer's anchor allocation letter to the exchanges
    "nse_post_anchor": "nse_post_anchor_v1.yaml",  # NSE security parameters (post anchor) / issue information
    "nse_bid_details": "nse_bid_details_v1.yaml",  # NSE bid details page: subscription by category, a snapshot
    "market_snapshot": "market_snapshot_v1.yaml",  # an IPO page from a market data site: ranked last
    # The abridged prospectus repeats the RHP's key facts and summary statements in a few pages, with
    # no contents page: read with the RHP's fields, searching every page.
    "abridged_prospectus": "fields_v1.yaml",
}


def load_specs(doc_type: str = "rhp", path: str | Path | None = None,
               extra_labels: Mapping[str, Sequence[str]] | None = None,
               learned_version: int | None = None) -> tuple[str, list[FieldSpec]]:
    """extra_labels: row names a checker approved (capcheck.extract.learning), already escaped.
    They widen a field's label only; the version then names the learned rule set used."""
    if path is None:
        if doc_type not in SPEC_FILES:
            raise ValueError(f"no field specification for document type {doc_type!r}")
        text = resources.files("capcheck.extract").joinpath(SPEC_FILES[doc_type]).read_text("utf-8")
    else:
        text = Path(path).read_text("utf-8")
    raw = yaml.safe_load(text)
    specs = []
    for f in raw["fields"]:
        if f["unit"] not in _UNIT_KINDS:
            raise ValueError(f"{f['id']}: unknown unit kind {f['unit']!r}")
        patterns = f.get("patterns") or ([f["pattern"]] if f.get("pattern") else [])
        specs.append(FieldSpec(
            id=f["id"], kind=f["kind"], unit=f["unit"], criticality=f["criticality"],
            sections=tuple(f.get("sections", ())),
            label=_label(f.get("label"), (extra_labels or {}).get(f["id"], ())),
            patterns=tuple(re.compile(_flexible_spaces(p), re.I | re.S) for p in patterns),
            unit_from=re.compile(f["unit_from"], re.I) if f.get("unit_from") else None,
            cover=bool(f.get("cover")), front_pages=int(f.get("front_pages", 0)),
            whole_line=bool(f.get("whole_line")),
            front_first=bool(f.get("front_first")),
            fallback=tuple(re.compile(_flexible_spaces(p), re.I | re.S) for p in f.get("fallback_patterns", ())),
            primary_source=f.get("primary_source"), note=f.get("note"), cell=f.get("cell"),
            zero_when=tuple(re.compile(_flexible_spaces(p), re.I | re.S) for p in f.get("zero_when", ())),
            supporting=bool(f.get("supporting")),
            heading=re.compile(f["heading"], re.I) if f.get("heading") else None,
            not_heading=re.compile(f["not_heading"], re.I) if f.get("not_heading") else None,
            not_after=re.compile(rf"(?:{_flexible_spaces(f['not_after'])})\s*$", re.I) if f.get("not_after") else None,
        ))
    version = raw["version"]
    if extra_labels and learned_version is not None:
        version = f"{version}+learned.v{learned_version}"
    return version, specs


def _label(base: str | None, extra: Sequence[str]) -> re.Pattern[str] | None:
    if not base:
        return None
    return re.compile(rf"^(?:{'|'.join([base, *extra])})$", re.I)


def clean_label(label: str) -> str:
    text = label.strip()
    for pattern in _LABEL_NOISE:
        text = pattern.sub(" ", text).strip()
    return re.sub(r"\s+", " ", text).strip(" :-")


def _candidate_id(field: str, page: int, bbox: BBox, period: str | None) -> str:
    raw = f"{field}|{page}|{period}|{bbox[0]:.1f},{bbox[1]:.1f}"
    return "c_" + hashlib.sha256(raw.encode()).hexdigest()[:10]


def _unit_for(spec: FieldSpec, table: Table, row: Row) -> Unit | None:
    if spec.unit == "percent":
        return Unit.PERCENT
    if spec.unit == "multiple":
        return Unit.MULTIPLE
    if spec.unit == "count":
        return Unit.COUNT
    if spec.unit == "rupee":
        return Unit.RUPEE
    return row.unit if row.unit not in (None, Unit.PERCENT, Unit.MULTIPLE, Unit.RUPEE) else table.unit


# "Basic (₹)", or "Basic, computed on the basis of restated profit / (loss) for the year"
_BARE_EPS = re.compile(r"^(basic(?: ?(?:and|&|/) ?diluted)?|diluted)"
                       r"\s*(?:\((?:in )?(?:₹|rs\.?|inr)\))?(?:\s*\((?:post|after)[ -](?:bonus|split)[^)]*\))?"
                       r"(?:\s*,\s*computed on the basis of\b.*)?$",
                       re.I)

# "Total" under "Shareholders' funds", also printed as a bare "I" (the row's number in the working)
_BARE_TOTAL = re.compile(r"^(?:(?:sub[- ]?)?total(?: ?\(?[A-Z](?: ?\+ ?[A-Z])+\)?)?|t o t a l|I)?$", re.I)


def label_matches(spec: FieldSpec, row: Row) -> bool:
    """The row's own name, or that name under its heading: a plain "Borrowings" row under
    "Non-current liabilities" reads as "non-current Borrowings", and "Basic (₹)" under
    "Earnings per equity share" reads as "Basic earnings per share"."""
    if spec.label is None:
        return False
    name = clean_label(row.label)
    if spec.label.match(name):
        return True
    if row.context == "eps":
        bare = _BARE_EPS.match(name)
        return bool(bare and spec.label.match(f"{bare.group(1)} earnings per share"))
    if row.context == "assets":
        return bool(_BARE_TOTAL.match(name) and spec.label.match("total assets"))
    if row.context == "equity":
        return bool(_BARE_TOTAL.match(name) and spec.label.match("total equity"))
    return bool(row.context and spec.label.match(f"{row.context} {name}"))


# The rows only a profit and loss statement (or a summary of one) prints.
_STATEMENT_ROW = re.compile(r"^(?:[IVX\d]{1,5}[.)]? )?total (?:income|revenue|expenses|expenditure)\b"
                            r"|\bbefore\b.*\btax|^(?:net )?profit\b(?! on\b)", re.I)
_ASSOCIATES_ROW = re.compile(r"\bshare (?:of|in) .*\b(?:associates?|joint ventures?)\b", re.I)


def _statement_row(spec: FieldSpec, table: Table) -> int:
    """Where to start looking in the table. "Other income" is also a line of a revenue split, so it counts only
    in a table that prints a total income or a profit. The profit for the period is the one after the share
    of associates' profit, when the table prints one before it and one after it."""
    if spec.id == "other_income" and not any(_STATEMENT_ROW.search(clean_label(r.label)) for r in table.rows):
        return len(table.rows)
    if spec.id == "pat":
        at = next((i for i, r in enumerate(table.rows) if _ASSOCIATES_ROW.search(r.label)), None)
        if at is not None and any(label_matches(spec, r) for r in table.rows[at + 1:]):
            return at + 1
    return 0


def _table_candidates(spec: FieldSpec, table: Table, section: str) -> list[Candidate]:
    # The end of the statement that ran over from the page before, then the page's own table.
    if table.before is not None and (hits := _table_candidates(spec, table.before, section)):
        return hits
    out = []
    for row in table.rows[_statement_row(spec, table):]:
        if not label_matches(spec, row):
            continue
        amounts = [c.column for c in row.cells if isinstance(c.value, Decimal) and c.value]
        printed = [c.column for c in row.cells]
        if any(amounts.count(k) > 1 or (printed.count(k) > 1 and k not in amounts) for k in printed):
            continue  # two figures over one heading: the columns are not the periods read
        if amounts and not any(table.columns[k].period for k in amounts):
            continue  # every amount stands under an undated heading, the dated ones hold only dashes
        if spec.id in {"long_term_borrowings", "short_term_borrowings"} and len(amounts) >= 2 \
                and len(amounts) < len(row.cells) and len({c.value for c in row.cells if c.value}) == 1:
            continue  # "506.09  -  506.09  506.09": one balance by when it is payable, not by year
        filled = set(amounts)
        shares = any("%" in c.text for c in row.cells)  # amounts and "% of total income" side by side
        for cell in row.cells:
            if cell.value == 0 and cell.column in filled:
                continue  # the dash of an empty note column beside the figure itself
            if shares and cell.value == 100 and spec.unit in {"money", "rupee"}:
                continue  # the 100% of a common-size table, its sign lost at the line end
            if spec.id in {"eps_basic", "eps_diluted"} and not amounts and cell.value == 0:
                continue  # a row of dashes states no earnings per share
            period = table.columns[cell.column].period
            if period is None:
                continue  # unlabelled column (e.g. a note-number column): never assign a period
            if "%" in cell.text and spec.unit in {"money", "rupee"}:
                continue  # a common-size table: the row as a share of income, not an amount
            value = cell.value if isinstance(cell.value, Decimal) else None
            out.append(Candidate(
                id=_candidate_id(spec.id, table.page, cell.bbox, period), field=spec.id, period=period,
                value=value, placeholder=cell.value == PLACEHOLDER, unit=_unit_for(spec, table, row),
                printed=cell.text, page=table.page, bbox=cell.bbox, quote=row.text[:500], section=section,
                label=row.label, foots=cell.column in row.foots,
            ))
        if out:
            break  # first matching row in a table is the statement line; later ones are breakdowns
    return out


def text_key(printed: str) -> str:
    """A name as printed, with line wrapping undone so two printings compare: runs of
    whitespace become one space and a hyphen that ended a line rejoins its word
    ("LONG- SHORT" -> "LONG-SHORT"; a spaced dash, "FUND - HDFC", is left alone)."""
    return re.sub(r"(?<=\S)-\s+(?=\S)", "-", " ".join(printed.split()))


def loose_key(printed: str) -> str:
    """Two printings of one name or sentence compare whatever their case and punctuation: the
    cover prints "ANKIT KUMAR, ARVIND ..." where the chapter prints "Ankit Kumar, Arvind ...",
    and an address printed on one line carries commas the five-line version does not."""
    return re.sub(r"[^a-z0-9]+", " ", text_key(printed).casefold()).strip()


def compact_key(printed: str) -> str:
    """Two printings of one name compare with every space and punctuation mark removed. A table
    column can wrap inside a single token: the main anchor table prints a fund code as
    "PENSPRESER10" with "4" on the next line, where the insurer table prints "PENSPRESER104"."""
    return re.sub(r"[^a-z0-9]+", "", text_key(printed).casefold())


def _is_token(word: Word, token: str) -> bool:
    """The printed word is the value itself, allowing a currency sign or trailing punctuation
    ("₹700.00/-" prints the Indian rupee suffix)."""
    return word.text.strip(",.;*#%\"“”").removesuffix("/-").removeprefix("₹") == token


def bare(text: str) -> str:
    """A printed word without the quote marks and punctuation that wrap it, so the words of a
    name or a sentence compare with the words on the page ('"Sarnoff' with 'Sarnoff')."""
    text = re.sub(r"(?<=[\w%])(?:\(\d{1,2}\))+(?=\W*$)", "", text)  # "2026(1)(2)": footnote numbers
    wrap = "\"“”'‘’()[]"
    return text.lstrip(wrap).rstrip(wrap + ",.;:#*^")  # in any order: '2026#', 'Unit");'


def _locate(page: Page, token: str, start: int) -> tuple[Word | None, BBox | None]:
    """The word(s) printing the token, searched from the start index first. A date is several
    words ("October 14, 2026"); the box then spans them all."""
    pieces = token.split()
    if len(pieces) == 1:
        word = next((w for w in page.words[start:] if _is_token(w, token)), None)
        word = word or next((w for w in page.words if _is_token(w, token)), None)
        return word, (word.bbox if word else None)
    words = page.words
    for first in (start, 0):
        for i in range(first, len(words) - len(pieces) + 1):
            if all(bare(words[i + k].text) == bare(p) for k, p in enumerate(pieces)):
                run = words[i: i + len(pieces)]
                return run[0], (min(w.bbox[0] for w in run), min(w.bbox[1] for w in run),
                                max(w.bbox[2] for w in run), max(w.bbox[3] for w in run))
    return None, None


def _caption_unit_above(page: Page, y: float, reach: float = 90.0) -> Unit | None:
    """Money unit from the nearest caption printed above a row, e.g. "(₹ in million)". Used on
    pages that carry several tables, where the page-level caption may belong to another one."""
    lines = [r for r in group_rows(page.words) if y - reach <= r[0].bbox[1] < y]
    for line in sorted(lines, key=lambda r: -r[0].bbox[1]):  # nearest first
        unit = detect_unit(" ".join(w.text for w in line))
        if unit is not None:
            return unit
    return None


def _row_candidates(spec: FieldSpec, table: Table, section: str, page: Page) -> list[Candidate]:
    """A labelled row whose columns are not periods (e.g. "at Floor Price" / "at Cap Price"):
    the spec names which value in the row is wanted."""
    out = []
    for row in table.rows:
        if not spec.label or spec.cell is None or not spec.label.match(clean_label(row.label)):
            continue
        try:
            cell = row.cells[spec.cell]
        except IndexError:
            continue
        value = cell.value if isinstance(cell.value, Decimal) else None
        out.append(Candidate(
            id=_candidate_id(spec.id, table.page, cell.bbox, None), field=spec.id, period=None, value=value,
            placeholder=cell.value == PLACEHOLDER,
            unit=_caption_unit_above(page, row.y) if spec.unit == "money" else _unit_for(spec, table, row),
            printed=cell.text,
            page=table.page, bbox=cell.bbox, quote=row.text[:500], section=section, label=row.label,
        ))
    return out


def _text_unit(spec: FieldSpec, joined: str) -> Unit | None:
    fixed = {"count": Unit.COUNT, "rupee": Unit.RUPEE, "multiple": Unit.MULTIPLE, "percent": Unit.PERCENT,
             "date": Unit.DATE, "text": Unit.TEXT}
    if spec.unit in fixed:
        return fixed[spec.unit]
    if spec.unit_from is not None and (m := spec.unit_from.search(joined)):
        return detect_unit(m.group(0))
    return None  # money with no stated unit on the page: verification will refuse it


def _text_candidates(spec: FieldSpec, page: Page, section: str) -> list[Candidate]:
    out = []
    if spec.whole_line:  # each line on its own: a value that runs to the end of the printed line
        lines = replace(spec, patterns=tuple(p for p in spec.patterns if p.pattern.startswith("^")))
        rest = tuple(p for p in spec.patterns if not p.pattern.startswith("^"))
        offset = 0
        if rest:  # the same value set over two lines, ended by the next heading
            out += _matches(replace(spec, patterns=rest), page, section, " ".join(page.lines), 0)
        for line in page.lines:
            out += _matches(lines, page, section, line, offset)
            offset += line.count(" ") + 1
        return out
    if spec.front_pages and page.number <= spec.front_pages and (ordered := page.in_reading_order()) is not None:
        # Cover boxes print a label over its value, boxes side by side at staggered heights: lines
        # grouped by height can put one box's label beside another box's date. The text layer's
        # own order keeps each label with its value, so it is used when it finds the field.
        found = _matches(spec, ordered, section, " ".join(ordered.lines), 0)
        if found:
            return found
    return _matches(spec, page, section, " ".join(page.lines), 0)


def _under_heading(spec: FieldSpec, text: str, at: int, reach: int = 400) -> bool:
    if spec.not_heading is None:
        return True
    before = text[max(0, at - reach):at]
    bad = [m.end() for m in spec.not_heading.finditer(before)]
    if not bad:
        return True
    good = [m.end() for m in spec.heading.finditer(before)] if spec.heading else []
    return bool(good) and max(good) > max(bad)


def _matches(spec: FieldSpec, page: Page, section: str, joined: str, offset: int) -> list[Candidate]:
    out = []
    for pattern in spec.patterns:
        for m in pattern.finditer(joined):
            if not _under_heading(spec, joined, m.start()):
                continue
            if spec.not_after is not None and spec.not_after.search(joined[max(0, m.start() - 80): m.start()]):
                continue
            token = m.group("value")
            value: Decimal | str | None
            try:
                if token == PLACEHOLDER:
                    value = None
                elif spec.unit == "date":
                    value = parse_date(token)
                elif spec.unit == "text":
                    value = text_key(token)
                else:
                    value = parse_number(token)
            except (NumberParseError, DateParseError):
                continue
            # Locate the printed token on the page for the citation box (first match after the label).
            value_start = offset + joined[: m.start("value")].count(" ")
            word, bbox = _locate(page, token, value_start)
            if word is None or bbox is None:
                continue  # cannot point to it on the page: not a usable candidate
            quote = joined[max(0, m.start() - 40): m.end() + 40].strip()
            out.append(Candidate(
                id=_candidate_id(spec.id, page.number, bbox, None), field=spec.id, period=None, value=value,
                placeholder=token == PLACEHOLDER, unit=_text_unit(spec, joined),
                printed=token if " " in token else word.text,
                page=page.number, bbox=bbox, quote=quote, section=section, label=m.group(0)[:120],
            ))
    for pattern in spec.zero_when:
        for m in pattern.finditer(joined):
            token = " ".join(m.group("value").split())
            value_start = offset + joined[: m.start("value")].count(" ")
            word, bbox = _locate(page, token, value_start)
            if word is None or bbox is None:
                continue
            quote = joined[max(0, m.start() - 40): m.end() + 40].strip()
            out.append(Candidate(
                id=_candidate_id(spec.id, page.number, bbox, None), field=spec.id, period=None, value=Decimal(0),
                placeholder=False, unit=_text_unit(spec, joined), printed=token,
                page=page.number, bbox=bbox, quote=quote, section=section, label=m.group(0)[:120], stated_zero=True,
            ))
    return out


# The auditors' report that opens the restated statements tabulates the total assets and revenue of
# the subsidiaries that other auditors audited.
_AUDITORS_REPORT = re.compile(r"\bdid not audit\b|\bother auditors\b", re.I)


def page_tables(pages: Sequence[Page]) -> Callable[[int], Table | None]:
    """The table on a page, read once and kept, with the header of the page before when it continues."""
    by_number = {p.number: p for p in pages}
    tables: dict[int, Table | None] = {}

    def table_on(n: int) -> Table | None:
        # From the first page of an unread run onwards, so a long run never recurses.
        first = n
        while first not in tables and first - 1 in by_number and first - 1 not in tables and n - first < 3:
            first -= 1
        for k in range(first, n + 1):
            if k in tables:
                continue
            table = read_table(by_number[k]) if k in by_number else None
            prev = tables.get(k - 1)
            if table and prev and table.above is not None:
                table = replace(table, above=None, before=_run_over(table.above, prev))
            if table and prev and all(c.period is None for c in table.columns):
                table = _drop_note_column(table, prev)
            if table and prev and all(c.period is None for c in table.columns):
                table = _continue_header(table, prev)
                if table.columns and table.columns[0].period:
                    _name_assets_total(table, prev)
            elif table and prev and _heading_repeated(table, prev, by_number[k]):
                table = replace(table, unit=prev.unit, unit_caption=prev.unit_caption)
                _name_assets_total(table, prev)
            tables[k] = table
        return tables[n]

    return table_on


def extract_candidates(pages: Sequence[Page], sections: SectionMap,
                       specs: Sequence[FieldSpec], *, tables_anywhere: bool = False,
                       tables_on: Callable[[int], Table | None] | None = None,
                       statement_pages: Collection[int] | None = None,
                       neutral_pages: Collection[int] = (),
                       alone_periods: Collection[str] = ()) -> dict[str, list[Candidate]]:
    """statement_pages: the only pages whose tables may give a figure of a period, in a document that
    prints consolidated and standalone statements. neutral_pages: pages that name neither set; a line there is
    read only when it repeats two figures already read, for the same periods, and contradicts none.
    alone_periods: periods the document gives on a standalone basis only, read from the other pages.

    tables_anywhere: a short document with no contents page (the abridged prospectus) prints the
    RHP's tables without its chapters, so a table line is read on every page that carries it. Each
    printing is a separate location, so they must agree before a value can be verified."""
    by_number = {p.number: p for p in pages}
    table_on = tables_on or page_tables(pages)
    result: dict[str, list[Candidate]] = {}
    for spec in specs:
        found: list[Candidate] = []
        if spec.cover and 1 in by_number and spec.kind == "text":
            found += _text_candidates(spec, by_number[1], "COVER PAGE")
        for n in range(2 if spec.cover else 1, spec.front_pages + 1):
            if n in by_number and spec.kind == "text":
                found += _text_candidates(spec, by_number[n], "COVER PAGES")
        if not spec.sections and not spec.front_pages and spec.kind == "text":  # short documents: every page
            for page in pages:
                found += _text_candidates(spec, page, "WHOLE DOCUMENT")
        if tables_anywhere and spec.kind == "table" and spec.sections:
            for page in pages:
                table = table_on(page.number)
                found += _table_candidates(spec, table, "WHOLE DOCUMENT") if table else []
        if not spec.sections and spec.kind == "row":
            for page in pages:
                table = table_on(page.number)
                found += _row_candidates(spec, table, "WHOLE DOCUMENT", page) if table else []
        skip = (tables_anywhere and spec.kind == "table") or (spec.front_first and bool(found))
        for name in ([] if skip else spec.sections):
            section = sections.find(name)
            if section is None:
                continue
            alone_read = read = False
            for n in range(section.start, section.end + 1):
                if spec.kind == "table":
                    neutral = statement_pages is not None and n not in statement_pages
                    if alone_periods and not neutral and (table := table_on(n)) \
                            and any(col.period in alone_periods for col in table.columns):
                        neutral = True  # it runs on from a consolidated page, but covers standalone years
                    if neutral and alone_periods and not alone_read and (table := table_on(n)):
                        alone = [h for h in _table_candidates(spec, table, section.title) if h.period in alone_periods]
                        found += alone
                        alone_read = bool(alone)
                    if read:
                        continue  # only the standalone years were still looked for
                    if neutral and n not in neutral_pages:
                        continue
                    if n in by_number and _AUDITORS_REPORT.search(" ".join(by_number[n].lines)):
                        continue  # its table gives the subsidiaries' share, not the group's figures
                    table = table_on(n)
                    hits = _table_candidates(spec, table, section.title) if table else []
                    if hits and neutral and not _repeats(hits, [f for f in found if f.period not in alone_periods]):
                        continue
                    if hits:
                        found += hits
                        read = True  # first table in a section carrying this line is the primary one
                        if not alone_periods:
                            break
                elif n in by_number:
                    found += _text_candidates(spec, by_number[n], section.title)
        if not found and spec.fallback:
            again = replace(spec, patterns=spec.fallback, front_pages=0)
            for n in range(1, max(spec.front_pages, 3) + 1):
                if n in by_number and not found:  # the cover, or the pages behind it
                    found += _text_candidates(again, by_number[n], "COVER PAGE")
        if not found and spec.kind == "table" and spec.sections == ("BASIS FOR OFFER PRICE",) and spec.label:
            # A ratio the Basis chapter leaves out is often in Risk Factors or Our Business.
            found = _anywhere(spec, pages, table_on)
        if spec.kind == "table" and not tables_anywhere:
            found += _dated_printing(spec, found, pages, table_on, statement_pages)
        result[spec.id] = _dedupe(found)
    return result


_STATEMENT_TITLE = re.compile(r"\bstatements? of (?:assets|profit|cash)", re.I)


def _repeats(hits: Sequence[Candidate], found: Sequence[Candidate]) -> bool:
    known = {c.period: c.value for c in found if c.value is not None}
    same = [known[c.period] == c.value for c in hits if c.period in known]
    return len(same) >= 2 and all(same)


def _dated_printing(spec: FieldSpec, found: Sequence[Candidate], pages: Sequence[Page],
                    table_on: Callable[[int], Table | None],
                    statement_pages: Collection[int] | None) -> list[Candidate]:
    """A statement whose heading leaves some columns without a date (the document prints one date three times):
    the same line is read from another printing of the statement that dates every column, only for the columns
    whose figure is exactly the same, two or more, with the others no more than a rounded digit away."""
    def line(table: Table) -> list[Decimal] | None:
        for row in table.rows[_statement_row(spec, table):]:
            if label_matches(spec, row):
                return [c.value for c in row.cells if isinstance(c.value, Decimal)]
        return None

    for number in dict.fromkeys(c.page for c in found):
        first = table_on(number)
        if first is None or all(c.period for c in first.columns) or not any(c.period for c in first.columns):
            continue
        figures = line(first)
        if not figures or len(figures) != len(first.columns):
            continue
        for page in pages:
            if page.number == number or (statement_pages is not None and page.number not in statement_pages) \
                    or not _STATEMENT_TITLE.search(" ".join(page.lines[:15])):
                continue
            table = table_on(page.number)
            if table is None or len(table.columns) != len(first.columns) or not all(c.period for c in table.columns):
                continue
            other = line(table)
            if other is None or len(other) != len(figures) \
                    or any(abs(a - b) > Decimal("0.01") for a, b in zip(figures, other, strict=True)):
                continue
            same = {table.columns[k].period for k, (a, b) in enumerate(zip(figures, other, strict=True)) if a == b}
            if sum(bool(a) and a == b for a, b in zip(figures, other, strict=True)) >= 2:
                return [c for c in _table_candidates(spec, table, "ANOTHER PRINTING") if c.period in same]
    return []


def _anywhere(spec: FieldSpec, pages: Sequence[Page], table_on: Callable[[int], Table | None]) -> list[Candidate]:
    word = re.compile(r"ebitda|ebidta|margin|return on|ro[ec]e?\b|order book", re.I)
    for page in pages:
        if not word.search(" ".join(page.lines)):
            continue
        table = table_on(page.number)
        if table and not table.company_columns and (hits := _table_candidates(spec, table, "ANOTHER CHAPTER")):
            return hits
    return []


def _run_over(above: Table, prev: Table) -> Table | None:
    """The last lines of a statement, printed at the top of the page where the next one starts. They take the
    columns of the page before, and only when every column lines up."""
    if all(c.period is None for c in above.columns):
        above = _drop_note_column(above, prev)
    if len(above.columns) != len(prev.columns):
        return None
    above = _continue_header(above, prev)
    if any(c.period is None for c in above.columns):
        return None
    _name_assets_total(above, prev)
    return above


_NEW_STATEMENT = re.compile(r"\b(?:statements?|annexure|balance sheet|notes? (?:no|to))\b|\bin (?:rs|inr)\b|₹", re.I)


def _heading_repeated(table: Table, prev: Table, page: Page) -> bool:
    """A statement that runs on to the next page under the same year headings, without its title or its
    unit: the same periods in the same order, two or more, and nothing above them that names another one."""
    periods = [c.period for c in table.columns]
    return (table.unit is None and prev.unit is not None and len(periods) >= 2 and None not in periods
            and periods == [c.period for c in prev.columns]
            and not _NEW_STATEMENT.search(" ".join(page.lines[:12])))


def _drop_note_column(table: Table, prev: Table) -> Table:
    """The page after the first repeats no "Notes" heading, so the note numbers look like a column of
    their own, to the left of every column the page before has."""
    first = table.columns[0].right
    if len(table.columns) != len(prev.columns) + 1 or first >= prev.columns[0].right - 40:
        return table
    rows = [replace(r, cells=[replace(c, column=c.column - 1) for c in r.cells if c.column > 0],
                    foots=frozenset(k - 1 for k in r.foots if k > 0)) for r in table.rows]
    return replace(table, columns=table.columns[1:], rows=[r for r in rows if r.cells])


def _name_assets_total(table: Table, prev: Table) -> None:
    """A balance sheet over two pages: the bare "Total" on the second page is total assets when it
    equals the total of the other side, on the first page. A rounded last digit may differ in a column."""
    def figures(row: Row) -> dict[int, Decimal]:
        return {c.column: c.value for c in row.cells if isinstance(c.value, Decimal)}

    before = [figures(r) for r in prev.rows if re.match(r"total(?: equity (?:and|&) liabilities.*)?$",
                                                        clean_label(r.label), re.I)]
    for row in table.rows:
        if row.context is None and re.match(r"total$", clean_label(row.label), re.I):
            mine = figures(row)
            if len(mine) >= 2 and any(mine.keys() == other.keys() and any(mine[k] == other[k] for k in mine)
                                      and all(abs(mine[k] - other[k]) <= Decimal("0.01") for k in mine)
                                      for other in before):
                row.context = "assets"


def _continue_header(table: Table, prev: Table) -> Table:
    """A statement that runs onto the next page often omits the period header. Reuse the
    previous page's periods only when every column lines up with one of its columns."""
    labelled = [c for c in prev.columns if c.period]
    if not labelled or table.company_columns or prev.company_columns:
        return table
    columns = []
    for col in table.columns:
        match = min(prev.columns, key=lambda c: abs(c.right - col.right))
        if abs(match.right - col.right) > 6:
            return table  # layout differs: leave periods unknown
        columns.append(match)
    if [c.period for c in columns].count(None) == len(columns):
        return table
    return Table(table.page, table.unit or prev.unit, table.unit_caption or prev.unit_caption, columns, table.rows)


def _dedupe(cands: list[Candidate]) -> list[Candidate]:
    seen: set[str] = set()
    out = []
    for c in cands:
        if c.id not in seen:
            seen.add(c.id)
            out.append(c)
    return out


def describe(c: Candidate) -> dict[str, Any]:
    return {"id": c.id, "period": c.period, "value": None if c.value is None else str(c.value),
            "placeholder": c.placeholder, "unit": c.unit.value if c.unit else None, "printed": c.printed,
            "page": c.page, "section": c.section, "quote": c.quote}
