"""Verbatim passages of the RHP for the IC note's background and annexure.

The note's prose (business overview, products, strengths, strategies, objects of the offer,
company history) and the biographies of directors and promoters are read as the RHP prints
them: a passage is the text under a chapter heading, cut at the end of its first paragraph,
and cited with its page and box like any figure. Nothing is summarised or reworded here; a
model may later write a summary over these passages (capcheck.llm.background), labelled
AI TEXT and citing the same pages.

Directors and promoters become fields of their own (director_01_name, _designation, _din,
_profile; promoter_01_name, _profile), found by the fixed SEBI wording "<Name> is the
<designation> of our Company". Strengths and strategies are the bold sub-headings of their
chapters (strength_01 ...), which the PDF reader marks from the font.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.candidates import Candidate, FieldSpec, _candidate_id, _locate, text_key
from capcheck.extract.verify import FieldResult, anchor_ok
from capcheck.pdf.model import BBox, Page, Word
from capcheck.pdf.sections import SectionMap

PASSAGE_CHARS = 900  # a first paragraph, cut at a sentence end
PROFILE_CHARS = 600
TITLE_CHARS = 200

# (field, chapter, heading on its own line)
PASSAGES: tuple[tuple[str, str, str], ...] = (
    ("passage_overview", "OUR BUSINESS", r"overview:?"),
    ("passage_strengths", "OUR BUSINESS", r"(?:our )?(?:competitive |key )?strengths:?"),
    ("passage_strategies", "OUR BUSINESS", r"(?:our |key )?(?:business )?strateg(?:y|ies):?"),
    ("passage_products", "OUR BUSINESS", r"(?:our )?products?(?: and services)?(?: portfolio)?:?"),
    ("passage_objects", "OBJECTS OF THE OFFER", r"objects of the (?:offer|issue)"),
    ("passage_history", "HISTORY AND CERTAIN CORPORATE MATTERS", r"brief history of (?:our|the) company:?"),
)
# Numbered lists of sub-headings: (field prefix, chapter, heading of the list, heading that ends it)
LISTS: tuple[tuple[str, str, str, str], ...] = (
    ("strength", "OUR BUSINESS", r"(?:our )?(?:competitive |key )?strengths:?",
     r"(?:our |key )?(?:business )?strateg(?:y|ies):?"),
    ("strategy", "OUR BUSINESS", r"(?:our |key )?(?:business )?strateg(?:y|ies):?",
     r"(?:our )?products?(?: and services)?(?: portfolio)?:?|.*"),
)
_NAME = r"[A-Z][A-Za-z'-]*(?: [A-Z][A-Za-z'-]*){1,4}"
_DESIGNATION = r"[A-Z][A-Za-z-]+(?: (?:and|of|&|[A-Z][A-Za-z-]+))*?"
# "<Name> is the Managing Director and Chief Executive Officer of our Company."
_PROFILE = re.compile(
    rf"(?:(?<=\. )|(?<=^)|(?<=Directors )|(?<=Director ))(?P<name>{_NAME}) is (?:the|an?) "
    rf"(?P<designation>{_DESIGNATION}) of (?:our|the) Company\.")
# "<Name>, born on July 13, 1982, aged 44 years, is the Executive Director ... of our Company."
# The name starts its line (the line above repeats it as a heading).
_PROMOTER_LINE = re.compile(rf"^(?P<name>{_NAME}),? (?:born on|aged) ")
_PROMOTER = re.compile(rf" is (?:the|an?|our) (?P<designation>{_DESIGNATION}) of (?:our|the) Company\.")
_DIN = re.compile(r"DIN:?\s*(?P<din>\d{8})")
_DIRECTORS_HEADING = re.compile(r"^brief profiles? of (?:our|the) (?:board of )?directors:?$", re.I)
_PROMOTERS_HEADING = re.compile(r"^details of (?:our|the) promoters?:?$", re.I)


@dataclass
class Passages:
    results: list[FieldResult] = field(default_factory=list)
    specs: list[FieldSpec] = field(default_factory=list)

    def add(self, name: str, text: str, page: Page, section: str, label: str) -> None:
        """A verbatim passage: copied from the cited box as printed, so one location suffices."""
        self.add_readings(name, [(text, page)], section, label, verbatim=True)

    def add_readings(self, name: str, readings: Sequence[tuple[str, Page]], section: str, label: str, *,
                     verbatim: bool = False) -> None:
        """A text value with one or more printings; two agreeing printings confirm a short token."""
        cands = []
        for text, page in readings:
            printed, text = " ".join(text.split()), text_key(text)
            word, bbox = _locate(page, text, 0) if text else (None, None)
            if word is None and printed != text:  # a word hyphenated on the page: "pre- payment"
                word, bbox = _locate(page, printed, 0)
            else:
                printed = text
            if word is None or bbox is None:
                continue
            cand = Candidate(id=_candidate_id(name, page.number, bbox, None), field=name, period=None, value=text,
                             placeholder=False, unit=Unit.TEXT, printed=printed, page=page.number, bbox=bbox,
                             quote=text[:300], section=section, label=label[:120])
            if anchor_ok(cand, {page.number: page}):
                cands.append(cand)
        if not cands:
            return
        self.specs.append(FieldSpec(id=name, kind="passage", unit="text", criticality="non_critical", sections=()))
        values = {c.value for c in cands}
        if len(values) > 1:
            detail = "; ".join(f"p{c.page}: {c.printed}" for c in cands)
            self.results.append(FieldResult(name, None, None, Unit.TEXT, Confidence.RED, ValidationStatus.CONFLICT,
                                            cands, ["anchor", "round_trip"],
                                            [f"agreement: sources disagree ({detail})"]))
            return
        passed = ["anchor", "round_trip"]
        failed: list[str] = []
        if verbatim:
            passed.append("verbatim: copied from the page as printed")
        elif len(cands) >= 2:
            passed.append(f"agreement: {len(cands)} locations (pages {', '.join(str(c.page) for c in cands)})")
        else:
            failed.append("agreement: single location only")
        confirmed = verbatim or len(cands) >= 2
        self.results.append(FieldResult(
            name, None, cands[0].value, Unit.TEXT, Confidence.GREEN if confirmed else Confidence.AMBER,
            ValidationStatus.VERIFIED if confirmed else ValidationStatus.NEEDS_REVIEW, cands, passed, failed,
            f"as printed under '{label}'" if verbatim else None))


# --- page helpers --------------------------------------------------------------------------


def line_words(page: Page) -> list[list[Word]]:
    rows: dict[int, list[Word]] = {}
    for w in page.words:
        rows.setdefault(w.line_no, []).append(w)
    return [ws for _, ws in sorted(rows.items())]


def _text(words: Iterable[Word]) -> str:
    return " ".join(w.text for w in words)


def _bold(words: Sequence[Word]) -> bool:
    return bool(words) and all(w.bold for w in words)


def _box(words: Sequence[Word]) -> BBox:
    return (min(w.bbox[0] for w in words), min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words), max(w.bbox[3] for w in words))


def _cut(text: str, limit: int) -> str:
    """The text, or its sentences that fit the limit."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(". "), head.rfind(".\""), head.rfind("”"))
    return head[: end + 1].strip() if end > 80 else head.rsplit(" ", 1)[0].strip()


def _chapter(pages: Sequence[Page], sections: SectionMap, name: str) -> list[Page]:
    sec = sections.find(name)
    if sec is None:
        return []
    return [p for p in pages if sec.contains(p.number)]


def _find_heading(chapter: Sequence[Page], heading: str) -> tuple[int, int] | None:
    """(index in chapter, line index) of the line that is just the heading: a bold line in
    capitals first ("OUR PRODUCTS"), then any bold line ("Overview"), then any line."""
    pattern = re.compile(rf"^{heading}$", re.I)
    found: list[tuple[int, int, int]] = []  # (rank, page index, line index)
    for i, page in enumerate(chapter):
        for j, words in enumerate(line_words(page)):
            text = _text(words).strip(" :")
            if pattern.match(text):
                rank = 0 if _bold(words) and text.isupper() else 1 if _bold(words) else 2
                found.append((rank, i, j))
    if not found:
        return None
    _, i, j = min(found)
    return i, j


def _paragraph_after(chapter: Sequence[Page], at: tuple[int, int], limit: int) -> tuple[str, Page] | None:
    """The first paragraph after a heading: body lines (bold sub-headings skipped) up to the
    first sentence end once the text is long enough, on the page the paragraph starts."""
    i, j = at
    start = j + 1
    for page in chapter[i:i + 2]:
        rows = line_words(page)
        taken: list[Word] = []
        for words in rows[start:]:
            if _bold(words):
                if taken:
                    break
                continue  # a sub-heading before the first paragraph
            text = _text(words)
            if text.isdigit():  # printed page number
                continue
            taken += words
            joined = _text(taken)
            if len(joined) >= 240 and text.rstrip().endswith((".", ".\"", ".”")):
                break
            if len(joined) >= limit:
                break
        if taken:
            return _cut(_text(taken), limit), page
        start = 0  # the heading closed its page: the paragraph begins the next one
    return None


_MARKER = r"\(?(?:\d{1,2}|[a-z]|[ivx]{1,5})[.)]"
# A title never ends here: the rest of it is on a line that was not read, or it is a table label.
_CUT_SHORT = re.compile(r"\b(?:the|of|and|for|to|by|in|with|an?|or|per|as|on|at|our)$", re.I)
_BULLET = re.compile(rf"{_MARKER}|[^A-Za-z0-9]{{1,3}}")  # printed beside a title as a piece of its own
RUNNING_HEADER_PAGES = 4  # a line on this many pages of the chapter is a page header, not a heading
LIST_GAP_PAGES = 3  # without a heading that ends it, a list does not pause for longer than this


def _subheadings(chapter: Sequence[Page], at: tuple[int, int], until: str) -> list[tuple[str, Page]]:
    """Bold lines between a heading and the next chapter heading: the titles of the
    strengths or strategies. A title over several lines is joined. Left out are table headings (something
    else is printed beside them), labels cut short, and the bold part of a quoted cross-reference."""
    stop = re.compile(rf"^{until}$", re.I)
    named_end = not stop.match("anything at all")  # the list ends at a given heading, in any case
    i, j = at
    found: list[tuple[str, Page, float]] = []
    headers = Counter(t for page in chapter for t in {_text(ws).strip() for ws in line_words(page)})
    plain = Counter(round(w.size, 1) for page in chapter[i:i + 8] for w in page.words if not w.bold)
    body = plain.most_common(1)[0][0] if plain else 0.0  # a title is never smaller than the text under it
    for page in chapter[i:]:
        rows = line_words(page)
        boxes = [_box(ws) for ws in rows]
        for k, words in enumerate(rows):
            if page is chapter[i] and k <= j:
                continue
            text = _text(words).strip()
            if not _bold(words):
                continue
            if stop.match(text) and (named_end or (text.isupper() and headers[text] < RUNNING_HEADER_PAGES)):
                return _one_style(found, paused=named_end)
            if text.isupper() or words[0].size < body - 0.4 or (k + 1 < len(rows) and _bold(rows[k + 1])):
                continue
            top, height = boxes[k][1], boxes[k][3] - boxes[k][1]
            if any(n != k and abs(boxes[n][1] - top) < height / 2
                   and not _BULLET.fullmatch(_text(rows[n]).strip()) for n in range(len(rows))):
                continue
            first = k
            while (first and _bold(rows[first - 1]) and boxes[first][1] - boxes[first - 1][1] < 1.4 * height
                   and boxes[first - 1][2] > 0.8 * page.width and -30 < boxes[first - 1][0] - boxes[first][0] < 5):
                first -= 1
            joined = first < k
            text = re.sub(rf"^{_MARKER}\s+", "", " ".join(_text(ws).strip() for ws in rows[first:k + 1]))
            before = " ".join(_text(ws) for ws in rows[max(0, first - 3):first])
            if (4 <= len(text.split()) <= (40 if joined else 25) and len(text) <= TITLE_CHARS and text[0].isupper()
                    and not re.search(r"[\"“”%₹]" if joined else r"[\d/\"“”%₹]", text)
                    and not text.endswith((":", ",")) and not _CUT_SHORT.search(text)
                    and before.rfind("“") <= before.rfind("”") and text not in [t for t, _, _ in found]):
                found.append((text, page, words[0].size))
    return _one_style(found)


def _one_style(found: Sequence[tuple[str, Page, float]], *, paused: bool = False) -> list[tuple[str, Page]]:
    """The titles of one list are printed in one size; a bold line in another size is not one of them.
    Unless the heading that ends the list was found (paused), a long pause ends it."""
    sizes = Counter(round(size, 1) for _, _, size in found)
    usual = sizes.most_common(1)[0][0] if sizes else 0.0
    titles = [(text, page) for text, page, size in found if abs(size - usual) <= 0.6]
    if not paused:
        for n, (before, after) in enumerate(zip(titles, titles[1:], strict=False), start=1):
            if after[1].number - before[1].number > LIST_GAP_PAGES:
                return titles[:n]
    return titles


# --- people --------------------------------------------------------------------------------


def _people(chapter: Sequence[Page], heading: re.Pattern[str], pattern: re.Pattern[str],
            limit: int) -> list[tuple[str, str, str, Page]]:
    """(name, designation, profile, page) for each "<Name> is the <designation> of our Company"
    sentence after the heading, the profile running to the next person or the page end."""
    found: list[tuple[str, str, str, Page]] = []
    started = heading is None
    for page in chapter:
        rows = line_words(page)
        if not started:
            for k, words in enumerate(rows):
                if heading.match(_text(words).strip()):
                    started, rows = True, rows[k + 1:]
                    break
            if not started:
                continue
        joined = " ".join(_text(ws) for ws in rows)
        matches = list(pattern.finditer(joined))
        for m, nxt in zip(matches, [*matches[1:], None], strict=False):
            end = nxt.start() if nxt else len(joined)
            profile = _cut(joined[m.start(): end], limit)
            found.append((m.group("name"), m.group("designation"), profile, page))
        if found and not matches and page is not chapter[0]:
            break  # the profiles have ended
    return found


def _promoters(chapter: Sequence[Page], limit: int) -> list[tuple[str, str, str, Page]]:
    """(name, designation, profile, page) for each promoter paragraph under "Details of our
    Promoters"; the paragraph runs to the next promoter's line or the cross-reference."""
    found: list[tuple[str, str, str, Page]] = []
    started = False
    for page in chapter:
        rows = line_words(page)
        starts = []
        for k, words in enumerate(rows):
            text = _text(words).strip()
            if not started:
                started = bool(_PROMOTERS_HEADING.match(text))
                continue
            if _PROMOTER_LINE.match(text):
                starts.append(k)
        for k, nxt in zip(starts, [*starts[1:], len(rows)], strict=False):
            lines = [_text(ws) for ws in rows[k:nxt]]
            end = next((i for i, t in enumerate(lines) if re.match(r"For .*complete profile", t)), len(lines))
            profile = _cut(" ".join(lines[:end]), limit)
            name = _PROMOTER_LINE.match(lines[0]).group("name")  # type: ignore[union-attr]
            m = _PROMOTER.search(profile)
            found.append((name, m.group("designation") if m else "", profile, page))
        if found and not starts:
            break
    return found


def _din_for(name: str, management: Sequence[Page], general: Sequence[Page]) -> list[tuple[str, Page]]:
    """The eight-digit DIN printed after the director's name: labelled "DIN:" in the board
    table of Our Management (a row may run onto the next page), and as a column of the
    board list in General Information."""
    out = []
    labelled = re.compile(rf"{re.escape(name)}\b.{{0,1500}}?{_DIN.pattern}", re.S)
    for page, following in zip(management, [*management[1:], None], strict=False):
        text = " ".join(page.lines)
        m = labelled.search(text + (" " + " ".join(following.lines) if following else ""))
        if m:
            out.append((m.group("din"), following if following and m.end("din") > len(text) else page))
            break
    column = re.compile(rf"{re.escape(name)}\b.{{0,160}}?\b(?P<din>\d{{8}})\b", re.S)
    for page in general:
        m = column.search(" ".join(page.lines))
        if m:
            out.append((m.group("din"), page))
            break
    return out


# --- entry point ---------------------------------------------------------------------------


def read_passages(pages: Sequence[Page], sections: SectionMap) -> Passages:
    out = Passages()
    for name, chapter_name, heading in PASSAGES:
        chapter = _chapter(pages, sections, chapter_name)
        at = _find_heading(chapter, heading)
        if at is None:
            continue
        para = _paragraph_after(chapter, at, PASSAGE_CHARS)
        if para:
            out.add(name, para[0], para[1], chapter_name, _text(line_words(chapter[at[0]])[at[1]]))

    for prefix, chapter_name, heading, until in LISTS:
        chapter = _chapter(pages, sections, chapter_name)
        at = _find_heading(chapter, heading)
        if at is None:
            continue
        for n, (title, page) in enumerate(_subheadings(chapter, at, until)[:12], start=1):
            out.add(f"{prefix}_{n:02d}", title, page, chapter_name, _text(line_words(chapter[at[0]])[at[1]]))

    management = _chapter(pages, sections, "OUR MANAGEMENT")
    general = _chapter(pages, sections, "GENERAL INFORMATION")
    for n, (who, designation, profile, page) in enumerate(
            _people(management, _DIRECTORS_HEADING, _PROFILE, PROFILE_CHARS)[:15], start=1):
        out.add(f"director_{n:02d}_name", who, page, "OUR MANAGEMENT", "Brief profiles of our Directors")
        out.add(f"director_{n:02d}_designation", designation, page, "OUR MANAGEMENT", who)
        out.add(f"director_{n:02d}_profile", profile, page, "OUR MANAGEMENT", who)
        out.add_readings(f"director_{n:02d}_din", _din_for(who, management, general), "OUR MANAGEMENT", who)

    promoters = _chapter(pages, sections, "OUR PROMOTERS AND PROMOTER GROUP")
    for n, (who, _designation, profile, page) in enumerate(_promoters(promoters, PROFILE_CHARS)[:10], start=1):
        out.add(f"promoter_{n:02d}_name", who, page, "OUR PROMOTERS AND PROMOTER GROUP", "Details of our Promoters")
        out.add(f"promoter_{n:02d}_profile", profile, page, "OUR PROMOTERS AND PROMOTER GROUP", who)
    return out

