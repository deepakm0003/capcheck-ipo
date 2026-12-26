"""The committee note's two small charts, drawn from the note's own tables.

They read the rows the reader sees below them, so a chart can never show a figure the note does not
state and trace. One colour, one axis each, every bar labelled with its value.
"""

from __future__ import annotations

import io
from decimal import Decimal, InvalidOperation

from PIL import Image, ImageDraw, ImageFont

from capcheck.note.model import ICNote, Table

BAR = "#2F6DB5"
MUTED = "#B4BDC9"
INK = "#1F232A"
GREY = "#666B75"
LINE = "#C9CED6"
SCALE = 4  # pixels for each point: sharp in print
WIDTH = 480  # points


def _value(text: str | None) -> Decimal | None:
    try:
        return Decimal((text or "").replace(",", "").replace("−", "-"))
    except InvalidOperation:
        return None


def _shown(note: ICNote, cell) -> str | None:
    return None if cell is None else note.refs[cell.ref].display if cell.ref else cell.text


def _tables(note: ICNote, section: str) -> list[Table]:
    return [b for s in note.sections if s.id == section for b in s.blocks if isinstance(b, Table)]


class _Canvas:
    def __init__(self, height: int):
        self.image = Image.new("RGB", (WIDTH * SCALE, height * SCALE), "white")
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x: float, y: float, text: str, size: float = 8.5, color: str = INK, anchor: str = "la") -> None:
        text = text.replace("₹", "Rs").replace("−", "-")  # the built-in font has neither sign
        self.draw.text((x * SCALE, y * SCALE), text, font=ImageFont.load_default(size * SCALE), fill=color,
                       anchor=anchor)

    def bar(self, x0: float, y0: float, x1: float, y1: float, color: str, corners: tuple) -> None:
        box = [min(x0, x1) * SCALE, min(y0, y1) * SCALE, max(x0, x1) * SCALE, max(y0, y1) * SCALE]
        if box[2] - box[0] < 1 or box[3] - box[1] < 1:
            return
        radius = min(3 * SCALE, (box[2] - box[0]) / 2, (box[3] - box[1]) / 2)
        self.draw.rounded_rectangle(box, radius=radius, fill=color, corners=corners)

    def line(self, x0: float, y0: float, x1: float, y1: float, color: str = LINE, width: float = 0.8) -> None:
        self.draw.line([x0 * SCALE, y0 * SCALE, x1 * SCALE, y1 * SCALE], fill=color, width=round(width * SCALE))

    def png(self) -> bytes:
        out = io.BytesIO()
        self.image.save(out, "PNG", dpi=(72 * SCALE, 72 * SCALE), optimize=True)
        return out.getvalue()


def performance(note: ICNote) -> tuple[bytes, str] | None:
    """(picture, words for a screen reader): revenue, profit and cash from operations by period, each on
    its own scale because they differ in size."""
    tables = _tables(note, "financials")
    if not tables:
        return None
    panels = []
    for start, title in (("Revenue from operations", "Revenue"), ("Profit after tax", "Profit after tax"),
                         ("Cash from operations", "Cash from operations")):
        periods, row = next(((t.columns[1:], r) for t in tables for r in t.rows if r.label.startswith(start)),
                            ([], None))
        # full years only: a part-year bar beside full years would look like a fall
        cells = [(p, _shown(note, c)) for p, c in zip(periods, row.cells, strict=False)
                 if p.startswith("FY")] if row else []
        points = [(p, t, v) for p, t in cells if (v := _value(t)) is not None]
        if len(points) >= 2:
            panels.append((title, points))
    if not panels:
        return None
    height, top, bottom = 118, 34, 100
    c = _Canvas(height)
    wide = WIDTH / 3
    for i, (title, points) in enumerate(panels):
        left = i * wide
        c.text(left + 4, 4, f"{title}, ₹ crore" if i == 0 else title, 9, INK)
        high = max(Decimal(0), *(v for *_, v in points))
        low = min(Decimal(0), *(v for *_, v in points))
        room = bottom - top - (12 if low < 0 else 0)
        unit = Decimal(room) / ((high - low) or 1)
        zero = top + float(high * unit)
        step = (wide - 24) / len(points)
        for k, (period, text, v) in enumerate(points):
            mid = left + 4 + step * (k + 0.5)
            end = zero - float(v * unit)
            up = v >= 0
            c.bar(mid - 11, zero, mid + 11, end, BAR, (up, up, not up, not up))
            c.text(mid, end - 2 if up else end + 2, text, 8, INK, "mb" if up else "mt")
            c.text(mid, height - 3, period, 8, GREY, "mb")
        c.line(left + 4, zero, left + wide - 20, zero)
    words = "; ".join(f"{t}: " + ", ".join(f"{p} {x}" for p, x, _ in pts) for t, pts in panels)
    return c.png(), f"Bar charts in ₹ crore. {words}."


def peers(note: ICNote) -> tuple[bytes, str] | None:
    """P/E of this issue (blue) beside its listed peers (grey), with the peer median as a line."""
    table = next((t for t in _tables(note, "valuation") if t.columns and t.columns[0] == "Listed peers"), None)
    if table is None or "P/E (x)" not in table.columns:
        return None
    at = table.columns.index("P/E (x)") - 1
    rows = [(r.label, _shown(note, r.cells[at])) for r in table.rows if at < len(r.cells)]
    bars = [(n, t, v) for n, t in rows if (v := _value(t)) is not None and v > 0]
    median = next((v for n, _, v in bars if n == "Peer median"), None)
    bars = [b for b in bars if b[0] != "Peer median"][:7]
    if len(bars) < 3 or not bars[0][0].endswith("(this issue)"):
        return None
    left, right, row_h, top = 190, WIDTH - 42, 15, 20
    height = top + row_h * len(bars) + 6
    c = _Canvas(height)
    c.text(4, 3, "Price to earnings (x), at the cap price", 9, INK)
    unit = Decimal(right - left) / max(v for *_, v in bars)
    for i, (name, text, v) in enumerate(bars):
        y = top + i * row_h
        short = name.replace(" Limited", "")
        c.text(left - 6, y + row_h / 2, short if len(short) <= 40 else short[:38] + "…", 8.5, INK, "rm")
        end = left + float(v * unit)
        c.bar(left, y + 3, end, y + row_h - 3, BAR if i == 0 else MUTED, (False, True, True, False))
        c.text(WIDTH - 6, y + row_h / 2, text, 8.5, INK, "rm")  # one column, clear of the median line
    if median is not None:
        x = left + float(median * unit)
        c.line(x, top - 2, x, height - 5, INK, 0.9)
        c.text(x, top - 4, f"Peer median {next(t for n, t in rows if n == 'Peer median')}", 8, GREY, "mb")
    c.line(left, top, left, height - 5)
    return c.png(), "Bar chart of price to earnings. " + ", ".join(f"{n} {t}" for n, t, _ in bars) + "."
