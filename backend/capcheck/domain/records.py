"""The five record types defined in the UC2 brief, plus the enums they share.

Records are immutable. A correction never edits a record: it creates a new version that
points to the one it supersedes, so source data is never overwritten.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class Confidence(StrEnum):
    GREEN = "GREEN"  # every deterministic check passed; auto-accepted
    AMBER = "AMBER"  # one soft check failed; analyst reviews
    RED = "RED"  # conflict, no anchor, or failed arithmetic; left blank until resolved


class ValidationStatus(StrEnum):
    VERIFIED = "verified"
    NEEDS_REVIEW = "needs_review"
    CONFLICT = "conflict"
    MISSING = "missing"
    NOT_APPLICABLE = "not_applicable"
    CORRECTED = "corrected"


class Criticality(StrEnum):
    CRITICAL = "critical"
    NON_CRITICAL = "non_critical"


class Basis(StrEnum):
    CONSOLIDATED = "consolidated"
    STANDALONE = "standalone"
    NOT_APPLICABLE = "n/a"


class ComplianceStatus(StrEnum):
    PASS = "pass"  # noqa: S105  # nosec B105 - status label, not a password
    FAIL = "fail"
    CONDITIONAL = "conditional"
    MANUAL_REVIEW = "manual_review"
    MONITORING = "monitoring"  # a post-listing rule with nothing to test yet: shown, never a pass, never a block


class Provenance(StrEnum):
    FACT = "FACT"  # extracted and cited
    CALC = "CALC"  # computed by the engine
    AI_TEXT = "AI TEXT"  # narrative written by a model over verified facts


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    ipo_id: UUID
    version: int = 1
    supersedes_id: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)


class SourceRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    file_name: str
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float] | None = None
    quote: str = Field(min_length=1, max_length=2000)


class SourceReading(BaseModel):
    """One source's reading of a field that sources disagree on. `rank` orders the source's
    authority (1 is the stock exchange); it informs a suggestion, never an automatic choice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Decimal | str
    unit: str | None = None
    source: SourceRef
    doc_type: str
    rank: int = Field(ge=1)
    authority: str
    suggested: bool = False  # the one reading that outranks every reading disagreeing with it


class ExtractedField(_Record):
    """Extracted Field Record: field name, value, unit, period, source, confidence, status."""

    field: str
    value: Decimal | str | None
    unit: str | None = None
    period: str | None = None
    basis: Basis = Basis.NOT_APPLICABLE
    source: SourceRef | None = None
    extractors: tuple[str, ...] = ()
    confidence: Confidence
    status: ValidationStatus
    criticality: Criticality = Criticality.CRITICAL
    checks_passed: tuple[str, ...] = ()
    checks_failed: tuple[str, ...] = ()
    note: str | None = None
    reason: str | None = None  # required when a person corrects a value (version > 1)
    created_by: str = "system"
    readings: tuple[SourceReading, ...] = ()  # every source's reading when sources disagree, best ranked first


class CalculatedMetric(_Record):
    """Calculated Metric Record: metric, result, formula, inputs, period, unit, exception."""

    metric: str
    result: Decimal | None
    formula: str
    inputs: dict[str, Decimal]
    input_record_ids: tuple[UUID, ...] = ()
    period: str | None = None
    unit: str
    exception: str | None = None


class ComplianceTest(_Record):
    """Compliance Test Record: rule, clause, threshold, actual, status, reviewer note."""

    rule_id: str
    description: str
    clause: str  # wording: "clause 4.2, page 7 of the policy extract", or that it is not yet linked
    clause_section: str | None = None  # the section number in the bank's policy extract, never its text
    clause_page: int | None = None  # the page of the scanned extract
    threshold: str
    actual: str | None
    status: ComplianceStatus
    headroom_crore: Decimal | None = None
    binding: bool = False
    policy_version: str
    reason: str
    reviewer_note: str | None = None


class NoteLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    provenance: Provenance
    sources: tuple[SourceRef, ...] = ()


class ICNoteSection(_Record):
    """IC Note Section: name, verified facts, calculated facts, narrative, sources, status."""

    section: str
    lines: tuple[NoteLine, ...]
    number_guard_ok: bool
    reviewer_status: str = "draft"


class AuditEvent(BaseModel):
    """Audit Event: actor, action, timestamp, before/after, reason, version (+ hash chain)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=1)
    actor: str
    role: str
    action: str
    entity: str
    entity_id: str | None = None
    before: dict | None = None
    after: dict | None = None
    reason: str | None = None
    version: int | None = None
    ts: datetime = Field(default_factory=utcnow)
    prev_hash: str
    hash: str
