"""Past IPOs and how they did, from the table every prospectus must carry.

SEBI's rules make each lead manager list its recent issues: issue price, listing date, opening
price, and the change in the closing price 30, 90 and 180 calendar days after listing beside the
change in the benchmark index. It is a filed document, so the figures need no market-data feed.

A row is taken only when it is complete and clear: a name, a price, a listing date, and three
separate columns after the opening price. Anything else is left out, never guessed.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pdfplumber

from capcheck.pdf.model import Page

DAYS = (30, 90, 180)
_TABLE = re.compile(r"(?:30th|90th|180th)\s+calendar|calendar\s+days?\s+from\s+(?:the\s+)?(?:date\s+of\s+)?listing"
                    r"|price information", re.I)
_MONTH = {m[:3].lower(): i for i, m in enumerate(
    ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"), 1)}
_MONEY = re.compile(r"^[₹`]? ?\d[\d,]*(?:\.\d+)?(?:/-)? ?(?:\(?\d*\)?|[*#^$@&]*)$")
# "-6.52%" is a fall, not a blank: a dash counts as "no figure yet" only when no digit follows it.
_NONE = re.compile(r"^(?:n\.?\s?a\b\.?|not\s*applicable|[-–—\s]*$|nil\b)", re.I)
_SIGNED = r"[(+\-–]?\s*[(+\-–]?\s*\d[\d,]*(?:\.\d+)?\s*%?\)?"


@dataclass(frozen=True)
class PastIssue:
    company: str
    listed: date
    issue_price: Decimal
    opening_price: Decimal
    change: tuple[Decimal | None, ...]  # closing price against the issue price, percent: 30, 90, 180 days
    index: tuple[Decimal | None, ...]  # the benchmark index over the same days, percent
    page: int


def _number(text: str) -> Decimal | None:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    if not m:
        return None
    value = Decimal(m.group().replace(",", ""))
    lead = text[:m.start()]
    return -value if re.search(r"[-–(]", lead) and "+" not in lead else value


def _price(text: str) -> Decimal | None:
    """A price; a footnote number set tight against it ("657.001") is not a third decimal."""
    m = re.match(r"^[₹`]?(\d[\d,]*(?:\.\d{1,2})?)", text)
    return Decimal(m.group(1).replace(",", "")) if m else None


def _date(text: str) -> date | None:
    """The one date a cell prints; its parts may wrap ("October 15, / 2024")."""
    found = set()
    for m in re.finditer(r"([A-Za-z]{3,9})[.,]?\s*(\d{1,2})(?:st|nd|rd|th)?\s*[,.]?\s*(20[12]\d)", text):
        if month := _MONTH.get(m.group(1)[:3].lower()):
            found.add((int(m.group(3)), month, int(m.group(2))))
    for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)?[-/. ]+([A-Za-z]{3,9}|\d{1,2})[-/., ]+(20[12]\d|\d{2})\b", text):
        month = int(m.group(2)) if m.group(2).isdigit() else _MONTH.get(m.group(2)[:3].lower())
        if month:
            found.add((int(m.group(3)) % 2000 + 2000, month, int(m.group(1))))
    if len(found) != 1:
        return None
    try:
        return date(*found.pop())
    except ValueError:
        return None


def _change(text: str) -> tuple[Decimal | None, Decimal | None] | None:
    """(change, index change) of one cell; (None, None) when the days have not passed."""
    text = text.strip()
    if not text or _NONE.match(text):
        return None, None
    m = re.match(rf"^({_SIGNED})\s*,?\s*[\[({{]\s*({_SIGNED})\s*[\])}}]?", text)
    if not m:
        return None
    return _number(m.group(1)), _number(m.group(2))


def read_row(cells: Sequence[str | None], page: int) -> PastIssue | None:
    """One table row: serial, name, size, price, (exchange,) listing date, opening price, three changes."""
    row = [" ".join((c or "").split()) for c in cells]
    at = next((i for i, c in enumerate(row) if i > 1 and _date(c)), None)
    if at is None:
        return None
    after = row[at + 1:]
    while after and not after[-1]:
        after.pop()
    filled = [c for c in after if c]  # a merged heading leaves empty cells beside each figure
    if len(filled) < 4 and len(filled) != len(after):
        return None  # a blank between figures: which days a figure belongs to is not certain
    after = filled
    if not 2 <= len(after) <= 4:
        return None
    prices = [c for c in row[2:at] if _MONEY.match(c)]
    if len(prices) < 2:
        return None
    name = re.sub(r"\s*[*#^$@&]+(?:\(?\d+\)?)?", "", row[1])
    name = re.sub(r"\s*(?:\(?\d{1,2}\)?)$", "", name).strip(" -–")
    issue, opening = _price(prices[-1]), _price(after[0])
    changes = [_change(c) for c in after[1:]]
    changes += [(None, None)] * (3 - len(changes))
    if len(name) < 4 or not issue or not opening or any(c is None for c in changes):
        return None
    return PastIssue(name, _date(row[at]), issue, opening, tuple(c[0] for c in changes),
                     tuple(c[1] for c in changes), page)


def table_pages(pages: Sequence[Page]) -> list[int]:
    """Pages that carry these tables, and the page after each, where a long table goes on."""
    named = {p.number for p in pages[len(pages) // 3:] if _TABLE.search(" ".join(p.lines))}
    return sorted(named | {n + 1 for n in named if n < len(pages)})


def read_past_issues(data: bytes, pages: Sequence[Page]) -> list[PastIssue]:
    out = []
    with pdfplumber.open(io.BytesIO(data), pages=table_pages(pages)) as pdf:
        for p in pdf.pages:
            for table in p.extract_tables():
                out += [r for cells in table if (r := read_row(cells, p.page_number))]
            p.close()
    return out


def company_key(name: str) -> str:
    text = re.sub(r"\([^)]*\)", " ", name.lower())
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(?:limited|ltd|private|pvt|india|the|and|&)\b\.?", " ", text))


def _same_company(a: str, b: str) -> bool:
    """Two printings of one name; a narrow column can cut the first letter or the end off."""
    a, b = sorted((company_key(a), company_key(b)), key=len)
    return a == b or len(a) >= 4 and (a[:9] in b or b[:9] in a or a[1:9] in b)


def _agreed(values: Sequence[Decimal], loose: Decimal = Decimal(0)) -> Decimal | None:
    """The figure most documents print; None when no figure leads."""
    counts = Counter(values).most_common()
    if len(counts) == 1 or counts[0][1] > counts[1][1] or max(values) - min(values) <= loose:
        return counts[0][0]
    return None


def _issue_price(values: Sequence[Decimal]) -> Decimal | None:
    """A footnote number set against a whole price ("1,119" + "1") makes ten times the price: the
    printing without it is the price."""
    clean = [v for v in values if not any(v != w and str(v).startswith(str(int(w))) and v > w * 5 for w in values)]
    return _agreed(clean)


def merge(found: Iterable[tuple[str, PastIssue]]) -> tuple[list[tuple[PastIssue, list[str]]], list[str]]:
    """One entry an IPO from (document, row) pairs, with the documents that print it. Where documents
    print different figures and none leads, that figure is dropped and reported."""
    groups: list[list[tuple[str, PastIssue]]] = []
    for doc, row in sorted(found, key=lambda t: (t[1].listed, -len(t[1].company))):
        home = next((g for g in groups if g[0][1].listed == row.listed and _same_company(g[0][1].company, row.company)),
                    None)
        if home is None:
            groups.append([(doc, row)])
        else:
            home.append((doc, row))
    out, conflicts = [], []
    for printed in groups:
        rows = [r for _, r in printed]
        # a narrow column splits words ("Natio nal"): the printing with the fewest pieces is whole
        name = min((r.company for r in rows), key=lambda n: (len(n.split()), -len(n)))
        price, opening = _issue_price([r.issue_price for r in rows]), _agreed([r.opening_price for r in rows])
        if price is None or opening is None:
            conflicts.append(f"{name}: issue or opening price differs between documents")
            continue
        change: list[Decimal | None] = []
        index: list[Decimal | None] = []
        for i, days in enumerate(DAYS):
            values = [r.change[i] for r in rows if r.change[i] is not None]
            best = _agreed(values, Decimal("0.11")) if values else None
            if values and best is None:
                conflicts.append(f"{name}, {days} days: {', '.join(str(v) for v in sorted(set(values)))}")
            change.append(best)
            marks = [r.index[i] for r in rows if r.change[i] == best and r.index[i] is not None]
            index.append(Counter(marks).most_common(1)[0][0] if best is not None and marks else None)
        out.append((PastIssue(name, rows[0].listed, price, opening, tuple(change), tuple(index), rows[0].page),
                    sorted({d for d, _ in printed})))
    return out, conflicts
