"""Synthetic scanned PDFs for the OCR tests: a page of text, and the same page as a picture
only, the way a scanner produces it. Every word in them is invented."""

from __future__ import annotations

import pymupdf

from capcheck.pdf.model import BBox
from capcheck.pdf.ocr import OCRWord, ocr_dpi
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend

WIDTH, HEIGHT = 595, 842


def text_pdf(pages: list[list[str]], *, fontsize: float = 9, leading: float = 18) -> bytes:
    """One page per list of lines, Helvetica, a text layer. Lines of up to about 110 characters
    fit the page at the default size; a longer line would run off it and lose its end."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=WIDTH, height=HEIGHT)
        y = 90.0
        for line in lines:
            page.insert_text((60, y), line, fontsize=fontsize, fontname="helv")
            y += leading
    return doc.tobytes()


def scan_pdf(pages: list[list[str]], *, dpi: int = 200, frame: float = 1.0, **kw) -> bytes:
    """The same pages rendered to grey images and put in a PDF with no text layer. `frame` below
    1 draws each picture smaller than the sheet, from its top left corner, as some filings do."""
    src = pymupdf.open(stream=text_pdf(pages, **kw), filetype="pdf")
    out = pymupdf.open()
    for page in src:
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        new = out.new_page(width=page.rect.width, height=page.rect.height)
        new.insert_image(pymupdf.Rect(0, 0, new.rect.width * frame, new.rect.height * frame), pixmap=pix)
    return out.tobytes()


def words_of(pdf: bytes) -> list[list[tuple[str, BBox]]]:
    """Each page's words with their boxes in points, read from a text layer."""
    with PyMuPDFBackend(pdf) as backend:
        return [[(w.text, w.bbox) for w in backend.read_page(i).words] for i in range(backend.page_count())]


class FakeOCR:
    """An engine that answers each page with words given in points (as a text layer would place
    them), converted to the pixels the backend renders at. `misread` swaps words, the way
    Tesseract prints a rupee sign as "%" or "~"."""

    name = "fake-ocr 1.0"

    def __init__(self, pages: list[list[tuple[str, BBox]]], *, width_pt: float = WIDTH, conf: float = 91.0,
                 misread: dict[str, str] | None = None):
        self.pages, self.conf, self.misread = list(pages), conf, misread or {}
        self.scale = ocr_dpi(width_pt) / 72.0
        self.calls = 0

    def read(self, png: bytes) -> list[OCRWord]:
        assert png[:8] == b"\x89PNG\r\n\x1a\n", "the backend hands the engine a PNG"
        self.calls += 1
        words = self.pages.pop(0) if self.pages else []
        out = []
        lines: dict[int, int] = {}  # a line per distinct top edge, as an engine groups words
        for text, (x0, y0, x1, y1) in words:
            px = tuple(round(v * self.scale) for v in (x0, y0, x1, y1))
            line = lines.setdefault(round(y0), len(lines) + 1)
            out.append(OCRWord(self.misread.get(text, text), px, (1, 1, line), self.conf))  # type: ignore[arg-type]
        return out
