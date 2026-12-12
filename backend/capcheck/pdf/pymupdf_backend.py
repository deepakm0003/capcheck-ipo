"""PyMuPDF backend. PyMuPDF is AGPL-3.0: it is used only behind PdfBackend so it can be
replaced by a permissively licensed parser (or a commercial PyMuPDF licence) before any
production deployment."""

from __future__ import annotations

import re

import pymupdf

from capcheck.pdf.model import BBox, HiddenReason, HiddenSpan, Page, Word
from capcheck.pdf.text import clean

_PAGE_NUMBER = re.compile(r"^\d{1,4}$")
_BAND = 0.08  # top/bottom share of the page where printed page numbers sit
_INVISIBLE_TYPE = 3  # text-trace type for render mode 3 (neither filled nor stroked)


def _overlap(a: BBox, b: BBox) -> float:
    """Share of a's area covered by b."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return 0.0 if w <= 0 or h <= 0 or area <= 0 else (w * h) / area


def _is_white(color: tuple[float, ...] | None) -> bool:
    return bool(color) and all(c >= 0.97 for c in color)


class PyMuPDFBackend:
    def __init__(self, source: str | bytes):
        if isinstance(source, bytes):
            self.doc = pymupdf.open(stream=source, filetype="pdf")
        else:
            self.doc = pymupdf.open(source)

    def close(self) -> None:
        self.doc.close()

    def __enter__(self) -> PyMuPDFBackend:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def page_count(self) -> int:
        return self.doc.page_count

    def _image_coverage(self, page: pymupdf.Page) -> float:
        area = page.rect.width * page.rect.height
        covered = 0.0
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"]) & page.rect
            covered += r.width * r.height if not r.is_empty else 0.0
        return min(covered / area, 1.0) if area else 0.0

    def _hidden_spans(self, page: pymupdf.Page, scan_like: bool) -> tuple[list[HiddenSpan], bool]:
        page_rect = page.rect
        hidden: list[HiddenSpan] = []
        ocr_layer = False
        has_dark_fill = any(d.get("fill") and not _is_white(d["fill"]) for d in page.get_drawings())
        for span in page.get_texttrace():
            text = clean("".join(chr(c[0]) for c in span["chars"])).strip()
            if not text:
                continue
            bbox: BBox = tuple(span["bbox"])  # type: ignore[assignment]
            reason = None
            if span["type"] == _INVISIBLE_TYPE:
                if scan_like:
                    ocr_layer = True  # invisible text over a page image is a normal OCR layer
                    continue
                reason = HiddenReason.INVISIBLE
            elif span.get("opacity", 1.0) == 0:
                reason = HiddenReason.TRANSPARENT
            elif span["size"] < 1:
                reason = HiddenReason.TINY
            elif _overlap(bbox, tuple(page_rect)) < 0.5:
                reason = HiddenReason.OFF_PAGE
            elif _is_white(span.get("color")) and not has_dark_fill and not scan_like:
                reason = HiddenReason.WHITE
            if reason:
                hidden.append(HiddenSpan(text, bbox, reason))
        return hidden, ocr_layer

    def _printed_number(self, words: list[Word], height: float) -> int | None:
        for w in words:
            mid_y = (w.bbox[1] + w.bbox[3]) / 2
            if (mid_y < height * _BAND or mid_y > height * (1 - _BAND)) and _PAGE_NUMBER.match(w.text):
                return int(w.text)
        return None

    def read_page(self, index: int) -> Page:
        page = self.doc[index]
        coverage = self._image_coverage(page)
        raw_words = page.get_text("words", sort=True)
        scan_like = coverage > 0.5
        hidden, ocr_layer = self._hidden_spans(page, scan_like)

        line_ids: dict[tuple[int, int], int] = {}
        words: list[Word] = []
        for x0, y0, x1, y1, text, block, line, _ in raw_words:
            text = clean(text)
            bbox = (x0, y0, x1, y1)
            if not text or any(_overlap(bbox, h.bbox) > 0.5 for h in hidden):
                continue  # hidden text never reaches extraction or the LLM
            line_no = line_ids.setdefault((block, line), len(line_ids))
            words.append(Word(text, bbox, line_no))

        return Page(
            index=index,
            width=page.rect.width,
            height=page.rect.height,
            words=words,
            printed_number=self._printed_number(words, page.rect.height),
            image_coverage=coverage,
            hidden=hidden,
            ocr_layer=ocr_layer,
        )
