"""Shape of the IC note.

A note is sections of paragraphs and tables. Text parts are fixed wording; every number is
a reference to one of:
  FACT   a value read from a document, with its page, position and quote
  CALC   a result of the calculation engine, with its formula and the references it used
  INPUT  a value an analyst entered (not in the documents), with who entered it and when
A paragraph may also be labelled AI TEXT: prose a model wrote over verbatim passages of the
RHP, which it cites (FACT references to the passages); such prose carries no figure at all.
So a reader can open any number and see where it came from, and a test can prove that no
text part carries a figure of its own.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from capcheck.domain.records import SourceRef

Kind = Literal["FACT", "CALC", "INPUT", "AI TEXT"]


class RefInput(BaseModel):
    name: str
    text: str
    ref: str | None = None


class NoteRef(BaseModel):
    id: str
    kind: Kind
    label: str
    display: str  # number only, for tables
    text: str  # number with its unit, for sentences
    unit: str
    period: str | None = None
    # FACT
    source: SourceRef | None = None
    field: str | None = None
    version: int | None = None
    confidence: str | None = None
    confirmed_by: str | None = None
    # CALC
    formula: str | None = None
    inputs: list[RefInput] = []
    exception: str | None = None
    # INPUT
    entered_by: str | None = None


class Part(BaseModel):
    text: str | None = None
    ref: str | None = None


class Para(BaseModel):
    kind: Literal["para"] = "para"
    heading: str | None = None  # a run-in heading, e.g. the background topic
    labels: list[Kind]
    tone: Literal["plain", "flag", "ok"] = "plain"
    parts: list[Part]
    bullet: bool = False  # a list item: the run-in heading, when given, opens the line


class Row(BaseModel):
    label: str
    labels: list[Kind]
    cells: list[Part | None]


class Table(BaseModel):
    kind: Literal["table"] = "table"
    columns: list[str]
    rows: list[Row]
    caption: str | None = None


Block = Annotated[Para | Table, Field(discriminator="kind")]


class Section(BaseModel):
    id: str
    title: str
    blocks: list[Block]


class NoteStats(BaseModel):
    facts: int
    calcs: int
    inputs: int
    ai_texts: int = 0
    pages_cited: int


class NoteDocument(BaseModel):
    id: UUID
    file_name: str
    doc_type: str
    sha256: str
    page_count: int


class ICNote(BaseModel):
    ipo_id: UUID
    issuer: str
    generated_at: datetime
    generated_by: str
    approval_state: str
    approval_label: str
    snapshot_sha256: str
    policy_version: str
    policy_conclusion: str
    max_allotment_crore: str | None
    binding_rule: str | None
    sections: list[Section]
    refs: dict[str, NoteRef]
    stats: NoteStats
    open_items: list[str]
    documents: list[NoteDocument]
