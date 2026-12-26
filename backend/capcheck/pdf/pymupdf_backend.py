"""PyMuPDF backend. PyMuPDF is AGPL-3.0: it is used only behind PdfBackend so it can be
replaced by a permissively licensed parser (or a commercial PyMuPDF licence) before any
production deployment."""

from __future__ import annotations

import logging
import re
from math import floor

import pymupdf

from capcheck.pdf.model import BBox, HiddenReason, HiddenSpan, Page, Word
from capcheck.pdf.ocr import OCREngine, OCRUnavailable, mean_confidence, ocr_dpi, words_from_ocr
from capcheck.pdf.text import clean

log = logging.getLogger(__name__)

_PAGE_NUMBER = re.compile(r"^\d{1,4}$")
_BAND = 0.08  # top/bottom share of the page where printed page numbers sit
_INVISIBLE_TYPE = 3  # text-trace type for render mode 3 (neither filled nor stroked)
_BOLD_FLAG = 16  # PyMuPDF span flag bit for a bold face


def _overlap(a: BBox, b: BBox) -> float:
    """Share of a's area covered by b."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return 0.0 if w <= 0 or h <= 0 or area <= 0 else (w * h) / area


def _is_white(color: tuple[float, ...] | None) -> bool:
    return bool(color) and all(c >= 0.97 for c in color)


def _style_of(bbox: BBox, styles: list[tuple[BBox, float, bool]]) -> tuple[float, bool]:
    """Size and weight of a word from the spans under it. A small-caps heading sets its first
    letter and the rest in separate spans, so the weight is the larger share of the word."""
    cover = [(o, size, bold) for box, size, bold in styles if (o := _overlap(bbox, box)) > 0.1]
    if not cover:
        return 0.0, False
    heavy = sum(o for o, _, bold in cover if bold)
    light = sum(o for o, _, bold in cover if not bold)
    return max(cover)[1], heavy > light


_BAND_HEIGHT = 8.0  # points; about one line of text


def _by_height(styles: list[tuple[BBox, float, bool]]) -> dict[int, list[tuple[BBox, float, bool]]]:
    """The spans of a page filed by the bands they cross, in their order. A word is compared only
    with spans at its own height: comparing each word with every span took most of the reading time."""
    bands: dict[int, list[tuple[BBox, float, bool]]] = {}
    for style in styles:
        for band in range(floor(style[0][1] / _BAND_HEIGHT), floor(style[0][3] / _BAND_HEIGHT) + 1):
            bands.setdefault(band, []).append(style)
    return bands


def _near(bbox: BBox, bands: dict[int, list[tuple[BBox, float, bool]]]) -> list[tuple[BBox, float, bool]]:
    first, last = floor(bbox[1] / _BAND_HEIGHT), floor(bbox[3] / _BAND_HEIGHT)
    if first == last:
        return bands.get(first, [])
    return list(dict.fromkeys(s for band in range(first, last + 1) for s in bands.get(band, [])))


class PyMuPDFBackend:
    def __init__(self, source: str | bytes, ocr: OCREngine | None = None):
        """`ocr`: a local engine for pages that have no text layer; None leaves such pages unread."""
        if isinstance(source, bytes):
            self.doc = pymupdf.open(stream=source, filetype="pdf")
        else:
            self.doc = pymupdf.open(source)
        self.ocr = ocr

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

    def _styles(self, page: pymupdf.Page) -> list[tuple[BBox, float, bool]]:
        """Font size and weight of every text span, so a heading can be told from body text
        (chapter sub-headings in an RHP are bold; the body is regular)."""
        out: list[tuple[BBox, float, bool]] = []
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        bold = bool(span.get("flags", 0) & _BOLD_FLAG) or "bold" in span.get("font", "").lower()
                        out.append((tuple(span["bbox"]), float(span.get("size", 0.0)), bold))  # type: ignore[arg-type]
        return out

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
        bands = _by_height(self._styles(page))
        for x0, y0, x1, y1, text, block, line, _ in raw_words:
            text = clean(text)
            bbox = (x0, y0, x1, y1)
            if not text or any(_overlap(bbox, h.bbox) > 0.5 for h in hidden):
                continue  # hidden text never reaches extraction or the LLM
            line_no = line_ids.setdefault((block, line), len(line_ids))
            words.append(Word(text, bbox, line_no, *_style_of(bbox, _near(bbox, bands)), reading=(block, line)))

        result = Page(
            index=index,
            width=page.rect.width,
            height=page.rect.height,
            words=words,
            printed_number=self._printed_number(words, page.rect.height),
            image_coverage=coverage,
            hidden=hidden,
            ocr_layer=ocr_layer,
        )
        if result.needs_ocr and self.ocr is not None:
            self._read_by_ocr(page, result)
        return result

    def _read_by_ocr(self, page: pymupdf.Page, result: Page) -> None:
        """A scan: render the page and let the local engine read it. Its words replace the (empty)
        text layer and the page is marked as OCR, with the engine's confidence."""
        dpi = ocr_dpi(page.rect.width)
        png = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")
        try:
            found = self.ocr.read(png)
        except OCRUnavailable as exc:
            log.warning("page %d: OCR failed, left unread: %s", result.number, exc)
            return
        result.words = words_from_ocr(found, 72.0 / dpi)
        result.printed_number = self._printed_number(result.words, result.height)
        result.ocr, result.ocr_engine, result.ocr_confidence = True, self.ocr.name, mean_confidence(found)
