"""What the issue money is for: the numbered list in the RHP's Objects of the Offer chapter.

Every prospectus with a fresh issue introduces the list the same way ("... to utilise the Net
Proceeds towards funding the following objects:") and numbers the items. Each item is copied as
printed and cited with its page; the numbering itself (1, 2, 3 or a, b, c or i, ii, iii) is the
check that none is skipped. A list that breaks its own numbering is not used. An issue with a
single purpose prints it in a sentence instead of a list.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from capcheck.extract.passages import Passages, _chapter, _text, line_words
from capcheck.pdf.model import Page
from capcheck.pdf.sections import SectionMap

CHAPTER = "OBJECTS OF THE OFFER"
MAX_ITEMS = 9
MAX_CHARS = 420
_ROMAN = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix")
_MARK = re.compile(r"^\(?(?P<mark>\d{1,2}|[a-z]|[ivx]{1,4})\s?[.):](?:\s+(?P<rest>.*))?$", re.I)
_BULLET = re.compile(r"^(?P<mark>[•●▪➢\uf0b7])\s*(?P<rest>.*)$")
_INTRO = re.compile(r"\b(?:proceeds|funds?|funding|utili[sz]\w*|proposes?|intends?)\b.{0,260}?"
                    r"\b(?:following(?: \w+){0,4} (?:objects?|purposes?)|(?:objects?|purposes?) (?:are|is) as follows)"
                    r"\b.{0,170}?(?P<end>:|-\s*$|$)", re.I)
# "The Net Proceeds are proposed to be utilised in the following manner:" may open a table with amounts
_MANNER = re.compile(r"\bproceeds\b.{0,60}\bproposed to be (?:used|utili[sz]ed)\b.{0,90}?"
                     r"\bfollowing (?:manner|table)\b(?P<end>:?)", re.I)
_AMOUNT = re.compile(r"^(?:up ?to )?(?:₹ ?)?(?:\[●\]|\d[\d,]*\.\d+|-)\W*(?:\(\d\))?$", re.I)
_SINGLE = re.compile(r"\bto utili[sz]e the Net Proceeds(?: (?:from|of) the (?:Fresh )?(?:Issue|Offer))? "
                     r"(?:towards|for) (?P<what>(?!the following|funding the following).{20,400}?)"
                     r"(?: \([^)]{0,50}Objects?\W*\))?\.(?=\s|$)", re.I)
# a line that opens the next paragraph, heading or table: it starts with a capital
_STOP = re.compile(r"^(?:\W*(?:[Cc]ollectively|[Hh]ereinafter)|[Oo]bjects?\W*\)|[\"“”]Objects?\b|The \w+"
                   r"|In addition|Further\b|We \w+|Our Company\b|(?:NET|Net) (?:(?:Issue|ISSUE) )?P|Requirements? "
                   r"|Utili[sz]ation of|Particulars|Issue Proceeds|Proceeds of|Means of|Gross|Total\b"
                   r"|Fresh Issue$|Offer for Sale$|FRESH ISSUE$|\(?\s*(?:₹|Rs|Amount|in ₹))")
# a printed page number or running title
_RUNNING = re.compile(r"^(?:page\b|\d+ ?\| ?p ?a ?g ?e)|red herring prospectus$", re.I)
_JOINED = re.compile(r"(?:\b(?:by|of|the|and|for|to|in|at|from|our|with)|,)$", re.I)  # the line runs on
_COLLECTIVE = re.compile(r"\s*\(?\W?\s*(?:collectively|hereinafter|together|referred)\b[^)]{0,60}\bobjects?\b", re.I)


def _nth(kind: str, n: int) -> str:
    return str(n) if kind == "digit" else chr(96 + n) if kind == "letter" else _ROMAN[n - 1]


def _kind(mark: str) -> str | None:
    """Which numbering a list's first mark opens."""
    return {"1": "digit", "a": "letter", "i": "roman"}.get(mark.lower())


def _trim(text: str) -> str:
    text = _COLLECTIVE.split(" ".join(text.split()))[0]
    return re.sub(r"[\s;,.]+(?:and)?$", "", text).strip()


def _items(rows: list[tuple[str, Page]], *, table: bool = False) -> list[tuple[str, Page]]:
    out: list[tuple[str, Page]] = []
    parts: list[str] = []
    page: Page | None = None
    kind: str | None = None
    closed = False  # the item's own cell has ended

    def close() -> None:
        nonlocal parts
        if page is not None and (text := _trim(" ".join(parts))):
            out.append((text, page))
        parts = []

    for text, at in rows:
        if table and text.isdigit() and text == _nth("digit", len(out) + (1 if parts else 0) + 1):
            text += "."  # a serial number in its own cell
        if text.isdigit() or not text or _RUNNING.search(text):
            continue
        m = _BULLET.match(text) or _MARK.match(text)
        n = len(out) + (1 if parts else 0) + 1
        if m and page is None:
            kind = "bullet" if _BULLET.match(text) else _kind(m.group("mark"))
            if kind is None:
                return []
        if m and kind and n <= MAX_ITEMS and (
                kind == "bullet" if _BULLET.match(text) else
                kind != "bullet" and m.group("mark").lower() == _nth(kind, n)):
            close()
            page, closed = at, False
            parts = [m.group("rest") or " "]
            continue
        if page is None:
            if not table and (len(text) > 60 or _STOP.match(text)):
                return []  # the introduction was not followed by a list
            continue
        done = " ".join(parts).strip()
        if table and _AMOUNT.match(text):
            closed = True
            continue
        if at is not page or (done and not _JOINED.search(done) and _STOP.match(text)) or (
                done.endswith(".") and text[:1].isupper()):
            break
        if closed or len(done) > MAX_CHARS:
            continue  # the amounts beside the item, or an item too long to show whole
        parts.append(text)
        if _COLLECTIVE.search(" ".join(parts)):
            break
    close()
    return out


def _inline(text: str, page: Page) -> list[tuple[str, Page]]:
    """A list run into its sentence: "(i) repaying borrowings; and (ii) general corporate purposes"."""
    parts = re.split(r"(?:^|\s)\(([ivx]{1,4}|[a-z]|\d)\)\s", text)
    marks = [m.lower() for m in parts[1::2]]
    kind = _kind(marks[0]) if marks else None
    if kind is None or len(marks) < 2 or marks != [_nth(kind, i + 1) for i in range(len(marks))][:MAX_ITEMS]:
        return []
    items = [_trim(re.split(r"(?<=[a-z)])\.\s", x)[0]) for x in parts[2::2]]
    return [(x, page) for x in items] if all(4 < len(x) <= MAX_CHARS for x in items) else []


def _after(rows: list[tuple[str, Page]], intro: re.Pattern[str], *, table: bool = False) -> list[tuple[str, Page]]:
    """The first list that an introduction leads to."""
    for k, (_, page) in enumerate(rows):
        lines = [t for t, p in rows[k:k + 4] if p is page]  # an introduction may run over several lines
        joined = " ".join(lines)
        m = intro.search(joined)
        if m is None or m.start() > len(lines[0]):
            continue
        used = length = 0
        while used < len(lines) and length < m.end():
            length += len(lines[used]) + 1
            used += 1
        tail = joined[m.end():length].strip()
        rest = rows[k + used:k + used + 70]
        items = (_inline(tail + " " + " ".join(t for t, _ in rest[:8]), page) if re.match(r"\(\w{1,4}\) ", tail)
                 else _items(rest, table=table))
        if items:
            return items
    return []


def object_items(chapter: Sequence[Page]) -> list[tuple[str, Page]]:
    rows = [(_text(ws).strip(), page) for page in chapter[:4] for ws in line_words(page)]
    if items := _after(rows, _INTRO):
        return items
    for page in chapter[:3]:
        if m := _SINGLE.search(" ".join(_text(ws) for ws in line_words(page))):
            what = m.group("what")
            return _inline(what, page) or [(_trim(what), page)]
    return _after(rows, _MANNER, table=True)


def read_objects(pages: Sequence[Page], sections: SectionMap) -> Passages:
    items = object_items(_chapter(pages, sections, CHAPTER))
    out = Passages()
    for n, (text, page) in enumerate(items, start=1):
        out.add(f"object_{n:02d}", text, page, CHAPTER, f"Object {n}")
    # all or nothing: a list with a purpose missing would mislead more than no list
    return out if len(out.results) == len(items) else Passages()
