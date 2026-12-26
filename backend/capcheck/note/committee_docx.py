"""Word copy of the committee note: plain, short, ready to circulate.

No tags, sources, names of approvers, times or versions. The trail behind every number is in the
evidence file and the Excel working, and on screen. A note that has not been approved says Draft
in its header, and nothing more about the approval.
"""

from __future__ import annotations

import io

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from capcheck.note.charts import peers, performance
from capcheck.note.docx_export import _safe, _shade
from capcheck.note.figures import BOARD, KEY
from capcheck.note.model import ICNote, Para, Section, Table

FONT = "Calibri"
INK = RGBColor(0x1F, 0x23, 0x2A)
GREY = RGBColor(0x66, 0x6B, 0x75)
ACCENT = RGBColor(0x1F, 0x3A, 0x5F)
RED = RGBColor(0xA6, 0x2B, 0x26)
GREEN = RGBColor(0x1E, 0x6A, 0x4C)
BODY = 10
CELL = 9
WIDTH = 17.0  # cm of text on an A4 page with these margins


def _font(style, size: float, color=INK, bold: bool | None = None) -> None:
    style.font.name = FONT
    style.font.size = Pt(size)
    style.font.color.rgb = color
    if bold is not None:
        style.font.bold = bold
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        fonts.set(qn(a), FONT)
    for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if fonts.get(qn(a)) is not None:
            del fonts.attrib[qn(a)]


def _write(p, text: str, *, size: float | None = None, color=None, bold: bool | None = None):
    r = p.add_run(_safe(text))
    if size:
        r.font.size = Pt(size)
    if color is not None:
        r.font.color.rgb = color
    if bold is not None:
        r.bold = bold
    return r


def _field(p, code: str) -> None:
    for kind, text in (("begin", None), (None, code), ("end", None)):
        r = p.add_run()
        r.font.size = Pt(8)
        r.font.color.rgb = GREY
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = text
        r._r.append(el)


def _borders(table, *, inside: bool = True) -> None:
    pr = table._tbl.tblPr
    el = OxmlElement("w:tblBorders")
    for side in ("top", "bottom", *(("insideH",) if inside else ())):
        b = OxmlElement(f"w:{side}")
        for k, v in (("val", "single"), ("sz", "4"), ("space", "0"), ("color", "C9CED6")):
            b.set(qn(f"w:{k}"), v)
        el.append(b)
    pr.append(el)


def _keep_row(row) -> None:
    pr = row._tr.get_or_add_trPr()
    pr.append(OxmlElement("w:cantSplit"))


def _gap(doc, size: float = 4) -> None:
    """A narrow empty line: Word joins two tables that have none between them."""
    p = doc.add_paragraph()
    _tight(p, 0, 0)
    p.paragraph_format.line_spacing = Pt(size + 2)
    mark = p._p.get_or_add_pPr()
    r = OxmlElement("w:rPr")
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size * 2)))
    r.append(sz)
    mark.append(r)


def _tight(p, before: float = 1.5, after: float = 1.5) -> None:
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)


def _text(note: ICNote, para: Para) -> str:
    return "".join(note.refs[x.ref].text if x.ref else x.text or "" for x in para.parts)


def _widths(columns: list[str], numeric: list[bool]) -> list[float]:
    n = len(columns)
    if n == 1:
        return [WIDTH]
    if n == 2:
        return [6.2, WIDTH - 6.2]
    if columns[0] == KEY:
        return [5.1, 3.4, 5.1, 3.4]
    if columns[0] == BOARD:
        return [3.7, 4.8, 3.9, 4.6]
    if columns[1] == "Requirement":
        return [3.7, 6.3, 3.6, 3.4]
    share = [1.0 if is_num else 1.4 for is_num in numeric]
    first = 7.4 if n == 3 else 5.6
    rest = (WIDTH - first) / sum(share[1:])
    return [first, *(s * rest for s in share[1:])]


def _table(doc, note: ICNote, t: Table) -> None:
    def cell_text(c) -> str:
        return "" if c is None else note.refs[c.ref].display if c.ref else c.text or ""

    n = len(t.columns)
    two = n == 2 and not all(t.columns)  # the decision box: blank lines to fill in
    numeric = [False] + [any(r.cells[i - 1] is not None and r.cells[i - 1].ref
                             and note.refs[r.cells[i - 1].ref].unit not in ("text", "date")
                             for r in t.rows if i - 1 < len(r.cells)) for i in range(1, n)]
    right = [is_num and n > 2 and t.columns[1] != "Requirement" for is_num in numeric]
    pair = t.columns[0] in (KEY, BOARD)
    if pair:
        right = [False] * n
    widths = _widths(t.columns, numeric)
    table = doc.add_table(rows=0, cols=n)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    _borders(table)
    if any(t.columns) and not pair:
        head = table.add_row()
        _keep_row(head)
        repeat = OxmlElement("w:tblHeader")
        head._tr.get_or_add_trPr().append(repeat)
        for i, c in enumerate(t.columns):
            p = head.cells[i].paragraphs[0]
            _tight(p, 2.5, 2.5)
            p.paragraph_format.keep_with_next = True
            _write(p, c.replace("(₹ crore)", "(₹\u00a0crore)"), size=CELL, bold=True, color=ACCENT)
            _shade(head.cells[i], "EAF0F6")
            if right[i]:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for k, row in enumerate(t.rows):
        cells = table.add_row()
        _keep_row(cells)
        for i, value in enumerate([row.label, *(cell_text(c) for c in row.cells)][:n]):
            p = cells.cells[i].paragraphs[0]
            _tight(p, 7 if two else 1.6, 7 if two else 1.6)
            if k < len(t.rows) - 1 and len(t.rows) <= 14:
                p.paragraph_format.keep_with_next = True
            part = row.cells[i - 1] if i else None
            text = value
            if (n == 2 or pair or t.columns[1] == "Requirement") and part is not None and part.ref:
                text = note.refs[part.ref].text  # with its unit, the only place it is stated
            if not text and i and not two and not pair:
                text = "–"
            color = {"Met": GREEN, "Not met": RED}.get(text) if i == n - 1 else None
            if pair and i % 2 == 0:
                color = GREY
            _write(p, text, size=CELL, color=color, bold=True if t.columns[0] == KEY and i % 2 or color in (GREEN, RED)
                   else None)
            if right[i]:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for row in table.rows:
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)
    _gap(doc)


def _signals(doc, note: ICNote, good: Section | None, bad: Section | None) -> None:
    """Strengths and red flags side by side."""
    table = doc.add_table(rows=2, cols=2)
    table.autofit = False
    _borders(table, inside=False)
    for i, (sec, title, color, fill) in enumerate(((good, "Strengths", GREEN, "E8F3EE"),
                                                   (bad, "Red flags", RED, "FAECEB"))):
        head, body = table.rows[0].cells[i], table.rows[1].cells[i]
        head.width = body.width = Cm(WIDTH / 2)
        _shade(head, fill)
        p = head.paragraphs[0]
        _tight(p, 3, 3)
        p.paragraph_format.keep_with_next = True
        _write(p, title, bold=True, color=color, size=11)
        blocks = [x for x in sec.blocks if isinstance(x, Para)] if sec else []
        for k, para in enumerate(blocks):
            p = body.paragraphs[0] if k == 0 else body.add_paragraph()
            _tight(p, 3, 3)
            _write(p, f"{para.heading}: ", bold=True, size=CELL + 0.5)
            _write(p, _text(note, para), size=CELL + 0.5)
        if not blocks:
            _write(body.paragraphs[0], "None found.", size=CELL + 0.5, color=GREY)
    _gap(doc)


def _para(doc, note: ICNote, para: Para, *, run_in: bool = False) -> None:
    text = _text(note, para)
    if para.bullet:
        p = doc.add_paragraph(style="List Bullet")
        _tight(p, 1, 2)
        if para.heading:
            _write(p, f"{para.heading}: ", bold=True)
        _write(p, text)
        return
    if para.heading and not run_in:
        h = doc.add_paragraph()
        _tight(h, 6, 1)
        h.paragraph_format.keep_with_next = True
        tone = {"flag": RED, "ok": GREEN}.get(para.tone, ACCENT)
        _write(h, para.heading, bold=True, color=tone)
    if not text:
        return
    p = doc.add_paragraph()
    _tight(p, 0, 5)
    if para.heading and run_in:
        _write(p, f"{para.heading}. ", bold=True)
    _write(p, text)


def _picture(doc, drawn: tuple[bytes, str] | None) -> None:
    if drawn is None:
        return
    p = doc.add_paragraph()
    _tight(p, 2, 6)
    shape = p.add_run().add_picture(io.BytesIO(drawn[0]), width=Cm(WIDTH))
    shape._inline.docPr.set("descr", _safe(drawn[1]))  # read aloud by a screen reader


def build_committee_docx(note: ICNote) -> bytes:
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.left_margin = page.right_margin = Cm(2)
    page.top_margin, page.bottom_margin = Cm(1.9), Cm(1.7)
    _font(doc.styles["Normal"], BODY)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.08
    _font(doc.styles["List Bullet"], BODY)
    _font(doc.styles["Title"], 20, ACCENT, True)
    _font(doc.styles["Heading 1"], 13.5, ACCENT, True)
    h1 = doc.styles["Heading 1"].paragraph_format
    h1.space_before, h1.space_after, h1.keep_with_next = Pt(13), Pt(4), True

    draft = "" if note.approval_state == "approved" else "Draft · "
    _write(page.header.paragraphs[0], f"{draft}Investment committee note · {note.issuer}", size=8, color=GREY)
    foot = page.footer.paragraphs[0]
    _write(foot, "For the investment committee. The decision is the committee's.     Page ", size=8, color=GREY)
    _field(foot, "PAGE")
    _write(foot, " of ", size=8, color=GREY)
    _field(foot, "NUMPAGES")

    top = doc.add_paragraph()
    _tight(top, 0, 0)
    _write(top, "INVESTMENT COMMITTEE NOTE", size=9, color=GREY, bold=True)
    title = doc.add_paragraph()
    _tight(title, 0, 2)
    _write(title, note.issuer, size=20, color=ACCENT, bold=True)
    sub = doc.add_paragraph()
    _tight(sub, 0, 6)
    _write(sub, f"Initial public offer · {note.generated_at.day} {note.generated_at:%B %Y}", color=GREY)

    by_id = {s.id: s for s in note.sections}
    number = 0
    for sec in note.sections:
        if sec.id in ("strengths", "flags", "neutral"):
            continue
        number += 1
        doc.add_heading(_safe(f"{number}. {sec.title}"), level=1)
        if sec.id == "financials":
            _picture(doc, performance(note))
        after_list = False
        for block in sec.blocks:
            if isinstance(block, Table):
                if after_list:
                    _gap(doc)
                _table(doc, note, block)
            else:
                _para(doc, note, block, run_in=sec.id == "risks")
            after_list = isinstance(block, Para) and block.bullet
        if sec.id == "valuation":
            _picture(doc, peers(note))
        if sec.id == "summary":
            _signals(doc, note, by_id.get("strengths"), by_id.get("flags"))
            if other := by_id.get("neutral"):
                h = doc.add_paragraph()
                _tight(h, 4, 1)
                h.paragraph_format.keep_with_next = True
                _write(h, "Also worth noting", bold=True, color=ACCENT)
                for block in other.blocks:
                    if isinstance(block, Para):
                        _para(doc, note, block)
    props = doc.core_properties
    props.title, props.author, props.comments = _safe(f"{note.issuer}: investment committee note"), "", ""
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
