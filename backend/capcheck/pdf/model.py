"""Library-neutral page model. Everything downstream (section locator, extractors, the
viewer's highlight boxes) uses these types, never a PDF library directly, so the parsing
backend can be swapped (PyMuPDF is AGPL; pdfplumber/pypdfium2 are permissive)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

BBox = tuple[float, float, float, float]  # x0, y0, x1, y1 in PDF points, origin top-left


class HiddenReason(StrEnum):
    INVISIBLE = "invisible render mode"
    TRANSPARENT = "fully transparent"
    TINY = "font size below 1 pt"
    OFF_PAGE = "outside the visible page"
    WHITE = "white text on a white page"


SCAN_COVERAGE = 0.25  # share of the page an image must cover for a page without text to count as a scan


@dataclass(frozen=True)
class Word:
    text: str
    bbox: BBox
    line_no: int  # (block, line) collapsed into a per-page line index
    size: float = 0.0
    bold: bool = False
    conf: float | None = None  # OCR confidence, 0 to 100; None for a word from a text layer


@dataclass(frozen=True)
class HiddenSpan:
    text: str
    bbox: BBox
    reason: HiddenReason


@dataclass
class Page:
    index: int  # 0-based physical page
    width: float
    height: float
    words: list[Word]
    printed_number: int | None = None  # number printed on the page (RHP references use these)
    image_coverage: float = 0.0  # share of page area covered by images
    hidden: list[HiddenSpan] = field(default_factory=list)
    ocr_layer: bool = False  # invisible text over a scan: a legitimate OCR layer, kept
    ocr: bool = False  # the words were read by local OCR of the page image, not from a text layer
    ocr_engine: str | None = None  # which engine read them, e.g. "tesseract 5.5.4"
    ocr_confidence: float | None = None  # the engine's mean word confidence, 0 to 100

    def __post_init__(self) -> None:
        self.words = join_spaced_minus(self.words)

    @property
    def number(self) -> int:
        """1-based physical page number, used for citations and the viewer."""
        return self.index + 1

    @property
    def needs_ocr(self) -> bool:
        """No text layer, and a picture where the text would be. Some filings draw the scanned
        page at about 70% of the sheet, so the picture covers just under half of it."""
        return len(self.text.strip()) < 30 and self.image_coverage > SCAN_COVERAGE

    @property
    def lines(self) -> list[str]:
        out: dict[int, list[str]] = {}
        for w in self.words:
            out.setdefault(w.line_no, []).append(w.text)
        return [" ".join(ws) for _, ws in sorted(out.items())]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


_DASH_WORDS = {"-", "–", "—", "−"}
_FIGURE = re.compile(r"^\d[\d,]*(?:\.\d+)?[#*^]?$")
_MINUS_GAP = 4.0  # points: a minus printed with a space before its figure ("- 63.22") sits this close


def join_spaced_minus(words: list[Word]) -> list[Word]:
    """"Other income - 63.22" prints the minus sign as a word of its own. Joined to its figure
    the cell reads -63.22, never a nil dash and 63.22. A dash between two figures ("2024 - 25"),
    one that follows another dash ("200,000 - - 200,000": two nil cells in running text) or one
    further from the figure than a space (a nil cell beside the next column) is left alone."""
    out: list[Word] = []
    i = 0
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else None
        prev = out[-1] if out else None
        if (nxt is not None and w.text in _DASH_WORDS and nxt.line_no == w.line_no and _FIGURE.match(nxt.text)
                and 0 <= nxt.bbox[0] - w.bbox[2] <= _MINUS_GAP
                and not (prev is not None and prev.line_no == w.line_no
                         and (_FIGURE.match(prev.text.strip("#*^")) or prev.text in _DASH_WORDS)
                         and 0 <= w.bbox[0] - prev.bbox[2] <= _MINUS_GAP)):
            box = (w.bbox[0], min(w.bbox[1], nxt.bbox[1]), nxt.bbox[2], max(w.bbox[3], nxt.bbox[3]))
            out.append(Word("-" + nxt.text, box, w.line_no, nxt.size, nxt.bold, nxt.conf))
            i += 2
            continue
        out.append(w)
        i += 1
    return out


class PdfBackend(Protocol):
    def page_count(self) -> int: ...
    def read_page(self, index: int) -> Page: ...
