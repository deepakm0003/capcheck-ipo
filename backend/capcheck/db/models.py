"""PostgreSQL schema.

Evidence and audit tables are append-only: corrections insert a new row with a higher
version that points to the row it supersedes. The migration adds triggers that reject
UPDATE, DELETE and TRUNCATE on these tables, and the application role is granted only
SELECT and INSERT.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# Tables whose rows may never be changed or removed once written.
APPEND_ONLY_TABLES = (
    "documents",
    "extracted_fields",
    "calculated_metrics",
    "compliance_tests",
    "conflict_decisions",
    "ic_note_sections",
    "approvals",
    "audit_events",
    "audit_checkpoints",
    "analyst_inputs",
    "submissions",
    "policy_confirmations",
)


class IPO(Base):
    __tablename__ = "ipos"

    id: Mapped[uuid.UUID] = _pk()
    issuer_name: Mapped[str] = mapped_column(String(300))
    board: Mapped[str] = mapped_column(String(20))  # mainboard | sme
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (CheckConstraint("board IN ('mainboard', 'sme')", name="board"),)


class Document(Base):
    """File registry required by Task 1 of the brief."""

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    file_name: Mapped[str] = mapped_column(String(300))
    doc_type: Mapped[str] = mapped_column(String(50))
    version_date: Mapped[str | None] = mapped_column(String(30))
    source_owner: Mapped[str] = mapped_column(String(100))
    confidentiality: Mapped[str] = mapped_column(String(20))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    page_count: Mapped[int] = mapped_column(Integer)
    original_key: Mapped[str] = mapped_column(String(500))  # hashed original, never served
    sanitised_key: Mapped[str | None] = mapped_column(String(500))  # copy shown in the viewer
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when downloaded
    source_url: Mapped[str | None] = mapped_column(String(2000))  # where it was downloaded from
    uploaded_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("confidentiality IN ('public', 'internal', 'confidential')", name="confidentiality"),
        UniqueConstraint("ipo_id", "sha256", name="uq_documents_ipo_sha256"),
    )


class ExtractedField(Base):
    __tablename__ = "extracted_fields"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    field: Mapped[str] = mapped_column(String(120), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("extracted_fields.id"))
    value: Mapped[str | None] = mapped_column(Text)  # exact decimal or text, never a float
    unit: Mapped[str | None] = mapped_column(String(40))
    period: Mapped[str | None] = mapped_column(String(40))
    basis: Mapped[str] = mapped_column(String(20), default="n/a")
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id"))
    page: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[list | None] = mapped_column(JSONB)
    quote: Mapped[str | None] = mapped_column(Text)
    extractors: Mapped[list] = mapped_column(JSONB, default=list)
    confidence: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20))
    criticality: Mapped[str] = mapped_column(String(20))
    checks_failed: Mapped[list] = mapped_column(JSONB, default=list)
    checks_passed: Mapped[list] = mapped_column(JSONB, default=list)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)  # mandatory for human corrections
    readings: Mapped[list | None] = mapped_column(JSONB)  # each source's reading when sources disagree
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("confidence IN ('GREEN', 'AMBER', 'RED')", name="confidence"),
        CheckConstraint("version = 1 OR (supersedes_id IS NOT NULL AND reason IS NOT NULL)", name="correction"),
        UniqueConstraint("ipo_id", "field", "period", "version", name="uq_extracted_fields_version",
                         postgresql_nulls_not_distinct=True),
    )


class CalculatedMetric(Base):
    __tablename__ = "calculated_metrics"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    metric: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1)
    result: Mapped[str | None] = mapped_column(Text)
    formula: Mapped[str] = mapped_column(Text)
    inputs: Mapped[dict] = mapped_column(JSONB)
    input_record_ids: Mapped[list] = mapped_column(JSONB, default=list)
    period: Mapped[str | None] = mapped_column(String(40))
    unit: Mapped[str] = mapped_column(String(40))
    exception: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class ComplianceTestRow(Base):
    __tablename__ = "compliance_tests"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    rule_id: Mapped[str] = mapped_column(String(80))
    clause: Mapped[str] = mapped_column(Text)
    threshold: Mapped[str] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    headroom_crore: Mapped[str | None] = mapped_column(Text)
    binding: Mapped[bool] = mapped_column(default=False)
    policy_version: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    reviewer_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("status IN ('pass', 'fail', 'conditional', 'manual_review', 'monitoring')", name="status"),
    )


class ConflictDecision(Base):
    """A reviewer's choice between disagreeing sources, with the reason (Task 3)."""

    __tablename__ = "conflict_decisions"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    field: Mapped[str] = mapped_column(String(120))
    candidates: Mapped[list] = mapped_column(JSONB)  # [{value, unit, document_id, page, quote}]
    chosen_value: Mapped[str | None] = mapped_column(Text)
    chosen_source: Mapped[dict | None] = mapped_column(JSONB)
    rationale: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()


class ICNoteSectionRow(Base):
    __tablename__ = "ic_note_sections"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    section: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1)
    lines: Mapped[list] = mapped_column(JSONB)  # [{text, provenance, sources}]
    number_guard_ok: Mapped[bool] = mapped_column()
    reviewer_status: Mapped[str] = mapped_column(String(20), default="draft")
    created_at: Mapped[datetime] = _created()


class Approval(Base):
    """Maker-checker: the checker must be a different person from the maker."""

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    maker_id: Mapped[str] = mapped_column(String(100))
    checker_id: Mapped[str] = mapped_column(String(100))
    decision: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("checker_id <> maker_id", name="maker_not_checker"),
        CheckConstraint("decision IN ('approved', 'rejected')", name="decision"),
        CheckConstraint("decision = 'approved' OR reason IS NOT NULL", name="reject_reason"),
    )


class AnalystInputs(Base):
    """Facts a person supplies that the documents do not state. Versioned, append-only."""

    __tablename__ = "analyst_inputs"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("analyst_inputs.id"))
    values: Mapped[dict] = mapped_column(JSONB)  # exact decimals as strings
    created_by: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("ipo_id", "version", name="uq_analyst_inputs_version"),)


class PolicyConfirmation(Base):
    """A checker's confirmation of one version of the policy rules. One row per version;
    append-only, so a confirmation is never silently withdrawn."""

    __tablename__ = "policy_confirmations"

    id: Mapped[uuid.UUID] = _pk()
    policy_version: Mapped[str] = mapped_column(String(40), unique=True)
    confirmed_by: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class Submission(Base):
    """A maker's request for approval of one hashed snapshot of fields and inputs."""

    __tablename__ = "submissions"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    submitted_by: Mapped[str] = mapped_column(String(100))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    snapshot_sha256: Mapped[str] = mapped_column(String(64))
    preparers: Mapped[list] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class ExtractionJob(Base):
    """Work queue state. Not evidence, so it is the one table rows may be updated in."""

    __tablename__ = "extraction_jobs"

    id: Mapped[uuid.UUID] = _pk()
    ipo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipos.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"))
    status: Mapped[str] = mapped_column(String(20))
    summary: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="status"),
    )


class AuditEventRow(Base):
    __tablename__ = "audit_events"

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    actor: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(30))
    action: Mapped[str] = mapped_column(String(60))
    entity: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int | None] = mapped_column(Integer)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class AuditCheckpoint(Base):
    __tablename__ = "audit_checkpoints"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    head_hash: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[str] = mapped_column(String(40))
    signature: Mapped[str] = mapped_column(Text)
    external_key: Mapped[str | None] = mapped_column(String(500))  # copy in S3 Object Lock
