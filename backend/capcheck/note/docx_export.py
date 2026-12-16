"""Word copy of the IC note. Every number carries a tag (F3, C7, I2, A1) that the appendices
resolve: facts to document, page and quote; calculations to formula and inputs; analyst
inputs to who entered them; AI-written text to the passages and pages it summarises. The
paper copy can be checked as fully as the screen, and follows the same section order."""

from __future__ import annotations

import io
import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from capcheck.note.model import ICNote, Para, Part, Table

FONT = "Arial"
INK = RGBColor(0x1C, 0x1B, 0x22)
GREY = RGBColor(0x6B, 0x68, 0x75)
RED = RGBColor(0xB3, 0x30, 0x2A)
GREEN = RGBColor(0x1E, 0x6A, 0x56)
PREFIX = {"FACT": "F", "CALC": "C", "INPUT": "I", "AI TEXT": "A"}
# Characters XML 1.0 does not allow; PDF text can contain them and Word would refuse the file.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _safe(text: str) -> str:
    return _NOT_XML.sub(" ", text)


class _Tags:
    def __init__(self, note: ICNote):
        self.note = note
        self.tags: dict[str, str] = {}
        self.counts = {"F": 0, "C": 0, "I": 0, "A": 0}

    def tag(self, ref_id: str) -> str:
        if ref_id not in self.tags:
            p = PREFIX[self.note.refs[ref_id].kind]
            self.counts[p] += 1
            self.tags[ref_id] = f"{p}{self.counts[p]}"
        return self.tags[ref_id]


def _shade(cell, hex_fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tc_pr.append(shd)


def _run(paragraph, text: str, *, bold: bool = False, size: float | None = None, color: RGBColor | None = None,
         superscript: bool = False):
    r = paragraph.add_run(_safe(text))
    r.bold = bold
    r.font.superscript = superscript
    if size:
        r.font.size = Pt(size)
    if color is not None:
        r.font.color.rgb = color
    return r


def _parts(paragraph, parts: list[Part], note: ICNote, tags: _Tags, *, table: bool = False) -> None:
    for part in parts:
        if part.ref:
            ref = note.refs[part.ref]
            _run(paragraph, ref.display if table else ref.text, bold=not table and ref.unit not in ("text", "date"))
            _run(paragraph, tags.tag(part.ref), size=7, color=GREY, superscript=True)
        elif part.text:
            _run(paragraph, part.text)


def _label(paragraph, labels: list[str], tone: str) -> None:
    color = RED if tone == "flag" else GREEN if tone == "ok" else GREY
    text = " + ".join(labels) if labels else "NOTE"
    _run(paragraph, f"{text}  ", size=7, color=color, bold=True)


def _table(doc, columns: list[str], rows: list[list[str]], widths: list[float] | None = None):
    t = doc.add_table(rows=1, cols=len(columns))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.LEFT
    for i, c in enumerate(columns):
        cell = t.rows[0].cells[i]
        cell.text = ""
        _run(cell.paragraphs[0], c, bold=True, size=8)
        _shade(cell, "E9E3D5")
    for row in rows:
        cells = t.add_row().cells
        for i, value in enumerate(row):
            cells[i].text = ""
            _run(cells[i].paragraphs[0], value, size=8)  # _run strips invalid characters
    return t


def build_note_docx(note: ICNote) -> bytes:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = FONT
    style.font.size = Pt(10)
    style.font.color.rgb = INK
    style.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for s in ("Heading 1", "Heading 2", "Title"):
        doc.styles[s].font.name = FONT
        doc.styles[s].font.color.rgb = INK
    tags = _Tags(note)

    section = doc.sections[0]
    header = section.header.paragraphs[0]
    _run(header, f"CapCheck IPO · Investment committee note · {note.issuer}", size=8, color=GREY)
    footer = section.footer.paragraphs[0]
    _run(footer, "Decision support for the investment committee; not investment advice. "
                 f"Status: {note.approval_label}.", size=7, color=GREY)

    doc.add_heading(_safe(f"{note.issuer}: IPO note"), level=0)
    status = doc.add_paragraph()
    _run(status, note.approval_label, bold=True, color=GREEN if note.approval_state == "approved" else RED)
    meta = doc.add_paragraph()
    _run(meta, f"Generated {note.generated_at:%d %b %Y %H:%M} UTC by {note.generated_by}. "
               f"Snapshot {note.snapshot_sha256[:16]}. Policy {note.policy_version}.", size=8, color=GREY)
    legend = doc.add_paragraph()
    _run(legend, "How to read this note: ", bold=True, size=8)
    _run(legend, "every number carries a tag. F = fact read from a document (Appendix A gives the page and the "
                 "printed text); C = calculated by the CapCheck engine (Appendix B gives the formula and inputs); "
                 "I = entered by an analyst, not in the documents (Appendix C); A = prose a model wrote over "
                 "passages of the RHP, carrying no figure, awaiting a person's review (Appendix D lists the "
                 "passages and pages it summarises). Numbers come only from the documents, the calculations or "
                 "the analyst inputs; the AI never writes one.", size=8)
    stats = doc.add_paragraph()
    _run(stats, f"{note.stats.facts} facts from {note.stats.pages_cited} cited pages · {note.stats.calcs} "
                f"calculations · {note.stats.inputs} analyst inputs · {note.stats.ai_texts} AI-written paragraphs",
         size=8, color=GREY)

    for sec in note.sections:
        doc.add_heading(_safe(sec.title), level=1)
        for block in sec.blocks:
            if isinstance(block, Para):
                if block.heading:
                    h = doc.add_paragraph()
                    _run(h, block.heading, bold=True, size=10)
                p = doc.add_paragraph()
                _label(p, list(block.labels), block.tone)
                _parts(p, block.parts, note, tags)
            elif isinstance(block, Table):
                t = doc.add_table(rows=1, cols=len(block.columns))
                t.style = "Table Grid"
                for i, c in enumerate(block.columns):
                    cell = t.rows[0].cells[i]
                    cell.text = ""
                    _run(cell.paragraphs[0], c, bold=True, size=8)
                    _shade(cell, "E9E3D5")
                for row in block.rows:
                    cells = t.add_row().cells
                    cells[0].text = ""
                    _run(cells[0].paragraphs[0], row.label, size=8)
                    for i, part in enumerate(row.cells, start=1):
                        if i >= len(cells):
                            break
                        cells[i].text = ""
                        para = cells[i].paragraphs[0]
                        if part is not None:
                            if part.ref:
                                para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                            _parts(para, [part], note, tags, table=True)
                        for r in para.runs:
                            if r.font.size is None:
                                r.font.size = Pt(8)
                if block.caption:
                    cap = doc.add_paragraph()
                    _run(cap, block.caption, size=7, color=GREY)

    if note.open_items:
        doc.add_heading("Open items", level=1)
        for item in note.open_items:
            p = doc.add_paragraph(style="List Bullet")
            _run(p, item, size=9)

    # Appendices, in tag order.
    ordered = sorted(tags.tags.items(), key=lambda kv: (kv[1][0], int(kv[1][1:])))
    # Inputs of calculations need tags too, so tag them before the appendices are written.
    for ref_id, _ in list(ordered):
        for i in note.refs[ref_id].inputs:
            if i.ref:
                tags.tag(i.ref)
    ordered = sorted(tags.tags.items(), key=lambda kv: (kv[1][0], int(kv[1][1:])))

    doc.add_heading("Appendix A: facts and where they were read", level=1)
    _table(doc, ["Tag", "Item", "Value", "Document, page", "Printed text", "Confirmed by"], [
        [tag, r.label, r.text, f"{r.source.file_name}, p. {r.source.page}" if r.source else "",
         r.source.quote[:160] if r.source else "", r.confirmed_by or "automatic checks"]
        for ref_id, tag in ordered if (r := note.refs[ref_id]).kind == "FACT"])

    doc.add_heading("Appendix B: calculations", level=1)
    _table(doc, ["Tag", "Item", "Result", "Formula", "Inputs"], [
        [tag, r.label, r.text if not r.exception else f"not calculated: {r.exception}", r.formula or "",
         ", ".join(f"{tags.tags.get(i.ref, '')} {i.name}" for i in r.inputs if i.ref)]
        for ref_id, tag in ordered if (r := note.refs[ref_id]).kind == "CALC"])

    inputs = [(ref_id, tag) for ref_id, tag in ordered if note.refs[ref_id].kind == "INPUT"]
    if inputs:
        doc.add_heading("Appendix C: analyst inputs", level=1)
        _table(doc, ["Tag", "Item", "Value", "Entered by", "Version"], [
            [tag, (r := note.refs[ref_id]).label, r.text, r.entered_by or "", str(r.version or "")]
            for ref_id, tag in inputs])

    ai_texts = [(ref_id, tag) for ref_id, tag in ordered if note.refs[ref_id].kind == "AI TEXT"]
    if ai_texts:
        doc.add_heading("Appendix D: AI-written text and the passages it summarises", level=1)
        _table(doc, ["Tag", "Item", "Written by", "Passages cited (tags)", "Pages"], [
            [tag, (r := note.refs[ref_id]).label, r.entered_by or "", 
             ", ".join(f"{tags.tags.get(i.ref, '')} {i.name}" for i in r.inputs if i.ref),
             ", ".join(sorted({str(note.refs[i.ref].source.page) for i in r.inputs
                               if i.ref and note.refs[i.ref].source}, key=int))]
            for ref_id, tag in ai_texts])
        why = doc.add_paragraph()
        _run(why, "AI-written text is a summary of the cited passages only. A guard refuses any reply that carries a "
                  "figure or a word of advice; the text stays marked for review until a person confirms it.",
             size=8, color=GREY)

    doc.add_heading("Source documents", level=1)
    _table(doc, ["Document", "Type", "Pages", "SHA-256"],
           [[d.file_name, d.doc_type, str(d.page_count), d.sha256] for d in note.documents])

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
