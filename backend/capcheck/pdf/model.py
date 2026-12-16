"""Library-neutral page model. Everything downstream (section locator, extractors, the
viewer's highlight boxes) uses these types, never a PDF library directly, so the parsing
backend can be swapped (PyMuPDF is AGPL; pdfplumber/pypdfium2 are permissive)."""

from __future__ import annotations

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

    @property
    def number(self) -> int:
        """1-based physical page number, used for citations and the viewer."""
        return self.index + 1

    @property
    def needs_ocr(self) -> bool:
        return len(self.text.strip()) < 30 and self.image_coverage > 0.5

    @property
    def lines(self) -> list[str]:
        out: dict[int, list[str]] = {}
        for w in self.words:
            out.setdefault(w.line_no, []).append(w.text)
        return [" ".join(ws) for _, ws in sorted(out.items())]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class PdfBackend(Protocol):
    def page_count(self) -> int: ...
    def read_page(self, index: int) -> Page: ...
