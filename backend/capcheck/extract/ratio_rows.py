"""EPS, return on net worth and net asset value by date, read line by line.

basis_tables.py reads these small tables from their column headings. SME prospectuses print them in
many shapes: serial numbers in front, "2024-25", "31.03.2026", "Financial Year 2025-2026", "February
2026", a part-year row below the weighted average. This second reader does not look at columns. It
follows the numbered headings of the chapter (EPS, RoNW, NAV) and reads each line as a date followed
only by figures. It fills what the first reader left out and never replaces what it read.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from capcheck.domain.numbers import Unit
from capcheck.extract.candidates import Candidate, _candidate_id
from capcheck.pdf.model import Page, Word
from capcheck.pdf.tables import group_rows

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?"
          r"|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_LEAD = (r"(?:\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})[.)]{0,2}\s+)?"
         r"(?:(?:restated )?(?:net asset value|nav)(?: \((?:nav|pre[- ]issue)\))?(?: per (?:equity )?shares?)? "
         r"|eps |ronw )?"
         # "For the period April 01, 2024 to May 21, 2024": the last day names the period
         rf"(?:(?:for )?(?:the )?period (?:from )?(?:\d{{1,2}}(?:st|nd|rd|th)? )?{_MONTH}(?: \d{{1,2}},?)? 20\d\d to )?"
         r"(?:(?:for|as)\s+)?(?:(?:the|on|at|of)\s+)*"
         r"(?:(?:stub |interim )?(?:(?:two|three|four|five|six|seven|eight|nine|ten|eleven|\d{1,2})[- ]months? ?)?"
         r"(?:period|quarter|financial year|fiscal year|year|fiscal)?(?:/ ?period)?,? ?)?"
         r"(?:end(?:ed|ing)\s+)?(?:(?:on|as (?:on|at)|as of)\s+)?")
_FORMS = (
    re.compile(rf"^{_LEAD}(?P<month>{_MONTH})\.? (?P<day>\d{{1,2}}),? (?P<year>20\d\d)", re.I),
    re.compile(rf"^{_LEAD}(?P<day>\d{{1,2}})(?:st|nd|rd|th)? (?P<month>{_MONTH}),? (?P<year>20\d\d)", re.I),
    re.compile(rf"^{_LEAD}(?P<day>\d{{1,2}})[./-](?P<mm>\d{{1,2}})[./-](?P<year>20\d\d)", re.I),
    re.compile(rf"^{_LEAD}(?P<month>{_MONTH}),? (?P<year>20\d\d)", re.I),
    re.compile(rf"^{_LEAD}(?:FY ?)?20\d\d ?[-–] ?(?P<fy>(?:20)?\d\d)(?![\d.])", re.I),
    re.compile(r"^(?:\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})[.)]{0,2}\s+)?(?:for |as (?:on|at) )?(?:the )?"
               r"(?:FY|fiscal(?: year)?|financial year) ?(?P<fy>20\d\d)(?![\d.])", re.I),
)
_RANGE_CUT = re.compile(rf"^(?:for )?(?:the )?period (?:from )?(?P<first>{_MONTH}) \d{{1,2}}, (?P<year>20\d\d) to "
                        rf"(?P<month>{_MONTH}) (?P<day>\d{{1,2}}),(?= )", re.I)
_WEIGHTED = re.compile(r"^(?:\(?(?:\d{1,2}|[a-z])[.)]{0,2}\s+)?weight(?:ed|age) average(?: (?:basic|diluted|&|and"
                       r"|eps|ronw|return on net ?worth|\(?rs\.?\)?|\(?₹\)?|\(?in\b|\(?%\)?|\(of [^)]*\)"
                       r"|for the (?:above )?(?:last )?(?:three|3) (?:fiscals?|financial years|years)))*", re.I)
_FIGURE = re.compile(r"^[(\-–]{0,2}(?:₹)?\d[\d,]*(?:\.\d+)?\)?%?\)?[*#^@$]*$")
_BLANK = re.compile(r"^(?:-|–|—|\[●\]|n\.?a\.?|nil)[*#^@]*$", re.I)
_MARK = re.compile(r"^(?:[*#^@$]+|\((?:not|un)[- ]?annuali[sz]ed\)|\(\d\)|\((?:standalone|consolidated)\))$", re.I)
_TOPICS = (
    ("other", re.compile(r"price ?(?:to|/) ?earn|\(?p ?/ ?e\)? ratio|industry|peer|key performance|comparison"
                         r"|weighted average cost|after the (?:issue|offer)|pre[- ]issue|minimum return", re.I)),
    ("ronw", re.compile(r"return on (?:restated )?net[- ]?worth|\bronw\b", re.I)),
    ("nav", re.compile(r"net asset value|\bnav\b", re.I)),
    ("eps", re.compile(r"earnings?.{0,20} per (?:equity )?share|\beps\b", re.I)),
)
_FIELDS = {"eps": ("eps_basic", "eps_diluted"), "ronw": ("ronw_reported",), "nav": ("nav_per_share",)}
_AVERAGES = {"eps_basic": "weighted_average_eps_basic", "eps_diluted": "weighted_average_eps_diluted",
             "ronw_reported": "weighted_average_ronw"}
_HEADING_WORDS = 22


@dataclass
class _Line:
    period: str | None  # None: the weighted average
    figures: list[tuple[Word, Decimal | None]]
    text: str
    page: int


@dataclass
class RatioRows:
    candidates: list[Candidate] = field(default_factory=list)
    weights: dict[tuple[str, str], Decimal] = field(default_factory=dict)


def _period(m: re.Match[str]) -> str | None:
    g = m.groupdict()
    if g.get("fy"):
        return f"FY{int(g['fy']) % 100:02d}"
    month = int(g["mm"]) if g.get("mm") else _MONTHS.index(g["month"][:3].lower()) + 1
    if not 1 <= month <= 12:
        return None
    year = int(g["year"]) % 100
    return f"FY{year:02d}" if month == 3 else f"{_MONTHS[month - 1].title()}-20{year:02d}"


def _number(text: str) -> Decimal:
    text = re.sub(r"[*#^@$]+$", "", text)
    body = re.sub(r"[^\d.]", "", text)
    return -Decimal(body) if text.startswith(("(", "-", "–")) else Decimal(body)


def _tail(words: Sequence[Word]) -> list[tuple[Word, Decimal | None]] | None:
    """The words after the date, when they are only figures, blanks and footnote marks."""
    out: list[tuple[Word, Decimal | None]] = []
    for w in words:
        if _FIGURE.match(w.text):
            out.append((w, _number(w.text)))
        elif _BLANK.match(w.text):
            out.append((w, None))
        elif not (_MARK.match(w.text) or re.match(r"^\(?(?:not|annualised|annualized|un-?annualised)\)?[*#]*$",
                                                 w.text, re.I)):
            return None
    return out


def _read(line: list[Word], following: list[Word] | None, page: int) -> _Line | None:
    text = " ".join(w.text for w in line)
    if m := _WEIGHTED.match(text):
        figures = _tail(line[len(m.group(0).split()):])
        return _Line(None, figures, text, page) if figures else None
    for n in range(min(len(line), 16), 1, -1):
        label = " ".join(w.text for w in line[:n])
        m = next((m for form in _FORMS if (m := form.match(label))), None)
        if m is None or re.sub(r"[*#^@$,:.()%\d ]*$", "", label[m.end():]).strip():
            continue
        # the shortest label that holds the whole date
        while n > 1 and any((k := form.match(" ".join(w.text for w in line[:n - 1]))) and k.group(0) == m.group(0)
                            for form in _FORMS):
            n -= 1
        figures = _tail(line[n:])
        period = _period(m)
        if figures and period:
            return _Line(period, figures, text, page)
        return None
    # "For the period May 22, 2024 to December 31, 26.57%", its year lost in the print: the year is the one before
    if (m := _RANGE_CUT.match(text)) and (figures := _tail(line[len(m.group(0).split()):])):
        full = _FORMS[0].match(f"{m.group('month')} {m.group('day')}, {m.group('year')}")
        if full and _MONTHS.index(m.group("month")[:3].lower()) > _MONTHS.index(m.group("first")[:3].lower()) \
                and (period := _period(full)):
            return _Line(period, figures, text, page)
    # "For the three-months period ended June 30, 0.21 0.20" with "2026*" on the line below
    cut = re.match(rf"^{_LEAD}{_MONTH} \d{{1,2}},", text, re.I)
    if cut and following and re.fullmatch(r"20\d\d[*#^@]*", following[0].text):
        n = len(cut.group(0).split())
        figures = _tail(line[n:])
        m = _FORMS[0].match(f"{cut.group(0)} {following[0].text[:4]}")
        if figures and m and (period := _period(m)):
            return _Line(period, figures, f"{text} {following[0].text}", page)
    return None


def read_ratio_rows(pages: Sequence[Page], section: str) -> RatioRows:
    out = RatioRows()
    topic = "other"
    table: list[_Line] = []

    def close() -> None:
        nonlocal table
        if topic in _FIELDS and table:
            _emit(topic, table, section, out)
        table = []

    for page in pages:
        lines = group_rows(page.words)
        for i, line in enumerate(lines):
            row = _read(line, lines[i + 1] if i + 1 < len(lines) else None, page.number)
            if row is not None:
                table.append(row)
                continue
            text = " ".join(w.text for w in line)
            if len(line) > _HEADING_WORDS:
                continue
            found = next((name for name, pattern in _TOPICS if pattern.search(text)), None)
            # Only a heading moves on: a numbered or short line, not a sentence of a note.
            heading = found is not None and (re.match(r"^(?:\d{1,2}|[A-Z]|[IVX]{1,4})[.)]", text) or len(line) <= 14) \
                and not re.search(r"\b(?:has been|is|are|was) (?:computed|calculated|derived|based)|=", text, re.I)
            if heading and found != topic:
                close()
                topic = found
    close()
    return out


def _product(line: _Line) -> bool:
    value, weight, product = (v for _, v in line.figures)
    return (value is not None and weight is not None and product is not None and weight in {1, 2, 3, 4, 5}
            and abs(value * weight - product) <= Decimal("0.05"))


def _emit(topic: str, table: list[_Line], section: str, out: RatioRows) -> None:
    names = _FIELDS[topic]
    years = [r for r in table if r.period and r.period.startswith("FY")]
    if not years:
        return
    width = max(len(r.figures) for r in years)
    if width == 3 and all(_product(r) for r in years if len(r.figures) == 3):
        # "Period | EPS | Weight | EPS x Weight": the last column only repeats the working.
        table = [_Line(r.period, r.figures[:2], r.text, r.page) if len(r.figures) == 3 else r for r in table]
        years, width = [r for r in table if r.period and r.period.startswith("FY")], 2
    whole = [r.figures[-1][1] for r in years if len(r.figures) == width]
    weighted = (width >= 2 and topic != "nav"
                and all(v is not None and v == v.to_integral_value() and 0 <= v <= 6 for v in whole)
                and len({v for v in whole}) == len(whole))
    columns = width - weighted
    if columns not in (1, 2) or (columns == 2 and topic != "eps"):
        return
    # One figure set across both EPS columns ("Weighted Average EPS 3.27") stands for both, when basic
    # and diluted are the same in every year.
    same = columns == 2 and all(len(r.figures) >= 2 and r.figures[0][1] == r.figures[1][1] for r in years)
    seen: set[str | None] = set()
    for r in table:
        values = r.figures[:columns]
        if same and len(r.figures) == 1:
            values = r.figures * 2
        if r.period in seen or len(values) < columns:
            continue
        seen.add(r.period)
        if weighted and r.period and len(r.figures) == width and r.figures[-1][1] is not None:
            for name in names:
                out.weights[(name, r.period)] = r.figures[-1][1]
        for k, name in enumerate(names):
            word, value = values[min(k, columns - 1)]
            fld = name if r.period else _AVERAGES.get(name)
            if value is None or fld is None:
                continue
            out.candidates.append(Candidate(
                id=_candidate_id(fld, r.page, word.bbox, r.period), field=fld, period=r.period, value=value,
                placeholder=False, unit=Unit.PERCENT if topic == "ronw" else Unit.RUPEE, printed=word.text,
                page=r.page, bbox=word.bbox, quote=r.text[:500], section=section, label=r.text[:160]))
