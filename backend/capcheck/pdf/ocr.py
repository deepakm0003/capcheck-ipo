"""Local OCR for scanned pages.

Tesseract (Apache-2.0) runs as a subprocess on this machine and reads a rendered page image;
no image or text leaves the machine. The engine returns words with boxes and a confidence,
which the PDF backend turns into the same Page model a text layer gives. A page read this way
is marked, so that a value read from it is never GREEN on its own: another document with a
text layer must agree first (see extract/verify.py and pipeline/extraction.py).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from capcheck.pdf.model import BBox, Word
from capcheck.pdf.text import clean


class OCRUnavailable(RuntimeError):
    """The engine is not installed, failed, or took too long. The page stays unread."""


@dataclass(frozen=True)
class OCRWord:
    text: str
    bbox: BBox  # pixels of the image the engine was given
    line: tuple[int, int, int]  # block, paragraph, line, as the engine groups them
    conf: float  # 0 to 100


class OCREngine(Protocol):
    @property
    def name(self) -> str: ...

    def read(self, png: bytes) -> list[OCRWord]: ...


# --- Tesseract ---------------------------------------------------------------------------

_TSV_COLUMNS = ("level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width",
                "height", "conf", "text")
_WORD_LEVEL = "5"


def parse_tsv(tsv: str) -> list[OCRWord]:
    """Words from Tesseract's TSV output, in the engine's reading order. Rows for blocks,
    paragraphs and lines (levels 1 to 4) carry no text and are skipped."""
    lines = tsv.splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    if tuple(header) != _TSV_COLUMNS:
        raise OCRUnavailable(f"unexpected OCR output columns: {header[:4]}")
    out = []
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) != len(header) or cols[0] != _WORD_LEVEL:
            continue
        text = cols[11].strip()
        try:
            conf = float(cols[10])
            left, top, width, height = (int(cols[i]) for i in (6, 7, 8, 9))
            block, par, ln = (int(cols[i]) for i in (2, 3, 4))
        except ValueError:
            continue
        if not text or conf < 0:
            continue
        out.append(OCRWord(text, (left, top, left + width, top + height), (block, par, ln), conf))
    return out


@lru_cache(maxsize=4)
def tesseract_version(cmd: str = "tesseract") -> str | None:
    """"tesseract 5.5.4" when the executable runs, else None."""
    path = shutil.which(cmd)
    if path is None:
        return None
    try:
        proc = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = (proc.stdout or proc.stderr).strip().splitlines()
    return first[0].strip() if first else None


class TesseractEngine:
    """Tesseract through its command line, reading the image from stdin and writing TSV."""

    def __init__(self, cmd: str = "tesseract", lang: str = "eng", psm: int = 3, timeout_s: float = 300.0,
                 tessdata_dir: str | None = None):
        self.cmd, self.lang, self.psm, self.timeout_s, self.tessdata_dir = cmd, lang, psm, timeout_s, tessdata_dir

    @property
    def name(self) -> str:
        return tesseract_version(self.cmd) or "tesseract"

    def read(self, png: bytes) -> list[OCRWord]:
        path = shutil.which(self.cmd)
        if path is None:
            raise OCRUnavailable(f"{self.cmd!r} is not installed or not on PATH")
        args = [path, "stdin", "-", "--psm", str(self.psm), "-l", self.lang]
        if self.tessdata_dir:
            args += ["--tessdata-dir", self.tessdata_dir]
        args.append("tsv")
        try:
            proc = subprocess.run(args, input=png, capture_output=True, timeout=self.timeout_s, check=False)  # noqa: S603
        except subprocess.TimeoutExpired as exc:
            raise OCRUnavailable(f"OCR took longer than {self.timeout_s:.0f} s") from exc
        except OSError as exc:
            raise OCRUnavailable(f"could not run {self.cmd!r}: {exc}") from exc
        if proc.returncode != 0:
            raise OCRUnavailable(proc.stderr.decode("utf-8", "replace").strip()[:300] or f"exit {proc.returncode}")
        return parse_tsv(proc.stdout.decode("utf-8", "replace"))


# --- from engine words to page words -----------------------------------------------------

# Tesseract has no glyph for ₹ in its English model and prints what it looks like instead. A
# lone one of these before a figure, or a token that starts with one, is the rupee sign; the
# figure itself is never changed. (The glyph read as a digit, "7700.00" for ₹700.00, cannot be
# told apart and is left as read: a pattern that needs the sign will then not match.)
# Real currency signs ($, £, €, ¥) are left alone: a document can mean them.
_RUPEE_PREFIX = re.compile(r"^(\(?)[%~§¢&](?=\d)")
_RUPEE_LONE = re.compile(r"^(\(?)[%~§¢&=]$")
_UNIT_AFTER = re.compile(r"^(?:in|million|crore|lakh|\[)", re.I)


def ocr_clean(text: str) -> str:
    return _RUPEE_PREFIX.sub(r"\1₹", clean(text))


def words_from_ocr(found: list[OCRWord], points_per_pixel: float) -> list[Word]:
    """Page-model words in PDF points, lines numbered in the engine's reading order."""
    line_ids: dict[tuple[int, int, int], int] = {}
    out: list[Word] = []
    for i, w in enumerate(found):
        text = ocr_clean(w.text)
        if (m := _RUPEE_LONE.match(text)) and i + 1 < len(found):
            after = found[i + 1].text
            if after[:1].isdigit() or _UNIT_AFTER.match(after):
                text = f"{m.group(1)}₹"
        if not text:
            continue
        x0, y0, x1, y1 = (v * points_per_pixel for v in w.bbox)
        out.append(Word(text, (x0, y0, x1, y1), line_ids.setdefault(w.line, len(line_ids)), conf=w.conf))
    return out


def mean_confidence(found: list[OCRWord]) -> float | None:
    return round(sum(w.conf for w in found) / len(found), 1) if found else None


def ocr_dpi(width_pt: float, target_px: int = 3000, lowest: int = 150, highest: int = 400) -> int:
    """Render so the page is about `target_px` wide: 300 to 400 dpi for an A4 scan, and no more
    than needed for a full newspaper page, whose scan is already large."""
    if width_pt <= 0:
        return 300
    return max(lowest, min(highest, round(target_px * 72 / width_pt)))
