"""PostgreSQL repository. Runs as the application role, which can only SELECT and INSERT
evidence; job status is the only row it may update."""

from __future__ import annotations

from dataclasses import asdict, replace
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from capcheck.db import models as m
from capcheck.domain.records import ExtractedField, SourceReading, SourceRef
from capcheck.store.repo import (
    AlreadyDecided,
    AnalystInputsRecord,
    DecisionRecord,
    DocumentRecord,
    DuplicateDocument,
    IPORecord,
    JobRecord,
    NotFound,
    PolicyConfirmationRecord,
    SubmissionRecord,
    chain_versions,
)

FIELDS_LOCK_KEY = 0x0CA9F1E1  # serialises version numbering per database
INPUTS_LOCK_KEY = 0x0CA91A9E


def _field_row(f: ExtractedField) -> m.ExtractedField:
    src = f.source
    return m.ExtractedField(
        id=f.id, ipo_id=f.ipo_id, field=f.field, version=f.version, supersedes_id=f.supersedes_id,
        value=None if f.value is None else str(f.value), unit=f.unit, period=f.period, basis=f.basis.value,
        document_id=src.document_id if src else None, page=src.page if src else None,
        bbox=list(src.bbox) if src and src.bbox else None, quote=src.quote if src else None,
        extractors=list(f.extractors), confidence=f.confidence.value, status=f.status.value,
        criticality=f.criticality.value, checks_failed=list(f.checks_failed), checks_passed=list(f.checks_passed),
        note=f.note, created_by=f.created_by, reason=f.reason, created_at=f.created_at,
        readings=[x.model_dump(mode="json") for x in f.readings] or None,
    )


def _field(row: m.ExtractedField, file_names: dict[UUID, str]) -> ExtractedField:
    source = None
    if row.document_id and row.page and row.quote:
        source = SourceRef(document_id=row.document_id, file_name=file_names.get(row.document_id, ""),
                           page=row.page, bbox=tuple(row.bbox) if row.bbox else None, quote=row.quote)
    value: Decimal | str | None = None
    if row.value is not None:
        try:
            value = Decimal(row.value)
        except ArithmeticError:
            value = row.value
    return ExtractedField(
        id=row.id, ipo_id=row.ipo_id, version=row.version, supersedes_id=row.supersedes_id, created_at=row.created_at,
        field=row.field, value=value, unit=row.unit, period=row.period, basis=row.basis, source=source,
        extractors=tuple(row.extractors or ()), confidence=row.confidence, status=row.status,
        criticality=row.criticality, checks_passed=tuple(row.checks_passed or ()),
        checks_failed=tuple(row.checks_failed or ()), note=row.note, reason=row.reason, created_by=row.created_by,
        readings=tuple(SourceReading.model_validate(x) for x in row.readings or ()),
    )


def _ipo(row: m.IPO) -> IPORecord:
    return IPORecord(issuer_name=row.issuer_name, board=row.board, created_by=row.created_by, id=row.id,
                     created_at=row.created_at)


def _doc(row: m.Document) -> DocumentRecord:
    return DocumentRecord(
        ipo_id=row.ipo_id, file_name=row.file_name, doc_type=row.doc_type, confidentiality=row.confidentiality,
        sha256=row.sha256, size_bytes=row.size_bytes, page_count=row.page_count, original_key=row.original_key,
        sanitised_key=row.sanitised_key, uploaded_by=row.uploaded_by, source_owner=row.source_owner,
        version_date=row.version_date, source_url=row.source_url, retrieved_at=row.retrieved_at, id=row.id,
        created_at=row.created_at,
    )


def _job(row: m.ExtractionJob) -> JobRecord:
    return JobRecord(ipo_id=row.ipo_id, document_id=row.document_id, requested_by=row.requested_by,
                     status=row.status, summary=row.summary, error=row.error, id=row.id,
                     created_at=row.created_at, finished_at=row.finished_at)


def _inputs(row: m.AnalystInputs) -> AnalystInputsRecord:
    return AnalystInputsRecord(ipo_id=row.ipo_id, values=dict(row.values), created_by=row.created_by,
                               reason=row.reason, version=row.version, supersedes_id=row.supersedes_id, id=row.id,
                               created_at=row.created_at)


def _submission(row: m.Submission) -> SubmissionRecord:
    return SubmissionRecord(ipo_id=row.ipo_id, submitted_by=row.submitted_by, snapshot=row.snapshot,
                            snapshot_sha256=row.snapshot_sha256, preparers=tuple(row.preparers), note=row.note,
                            id=row.id, created_at=row.created_at)


def _decision(row: m.Approval) -> DecisionRecord:
    return DecisionRecord(submission_id=row.entity_id, ipo_id=row.ipo_id, maker_id=row.maker_id,
                          checker_id=row.checker_id, decision=row.decision, reason=row.reason, id=row.id,
                          created_at=row.created_at)


def _confirmation(row: m.PolicyConfirmation) -> PolicyConfirmationRecord:
    return PolicyConfirmationRecord(policy_version=row.policy_version, confirmed_by=row.confirmed_by,
                                    reason=row.reason, id=row.id, created_at=row.created_at)


class SqlRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def create_ipo(self, ipo: IPORecord) -> IPORecord:
        with Session(self.engine) as s, s.begin():
            s.add(m.IPO(**asdict(ipo)))
        return ipo

    def get_ipo(self, ipo_id: UUID) -> IPORecord:
        with Session(self.engine) as s:
            row = s.get(m.IPO, ipo_id)
            if row is None:
                raise NotFound(f"IPO {ipo_id} not found")
            return _ipo(row)

    def rename_ipo(self, ipo_id: UUID, issuer_name: str) -> IPORecord:
        with Session(self.engine) as s, s.begin():
            row = s.get(m.IPO, ipo_id)
            if row is None:
                raise NotFound(f"IPO {ipo_id} not found")
            row.issuer_name = issuer_name
        return self.get_ipo(ipo_id)

    def list_ipos(self) -> list[IPORecord]:
        with Session(self.engine) as s:
            return [_ipo(r) for r in s.scalars(select(m.IPO).order_by(m.IPO.created_at.desc()))]

    def add_document(self, doc: DocumentRecord) -> DocumentRecord:
        self.get_ipo(doc.ipo_id)
        try:
            with Session(self.engine) as s, s.begin():
                s.add(m.Document(**asdict(doc)))
        except IntegrityError:
            with Session(self.engine) as s:
                existing = s.scalars(select(m.Document).where(m.Document.ipo_id == doc.ipo_id,
                                                              m.Document.sha256 == doc.sha256)).first()
            if existing is None:
                raise
            raise DuplicateDocument(_doc(existing)) from None
        return doc

    def get_document(self, document_id: UUID) -> DocumentRecord:
        with Session(self.engine) as s:
            row = s.get(m.Document, document_id)
            if row is None:
                raise NotFound(f"document {document_id} not found")
            return _doc(row)

    def list_documents(self, ipo_id: UUID) -> list[DocumentRecord]:
        with Session(self.engine) as s:
            return [_doc(r) for r in s.scalars(select(m.Document).where(m.Document.ipo_id == ipo_id))]

    def _file_names(self, s: Session, ipo_id: UUID) -> dict[UUID, str]:
        return dict(s.execute(select(m.Document.id, m.Document.file_name).where(m.Document.ipo_id == ipo_id)).all())

    def _latest_rows(self, s: Session, ipo_id: UUID) -> list[m.ExtractedField]:
        f = m.ExtractedField
        newest = (select(f.field, f.period, func.max(f.version).label("v")).where(f.ipo_id == ipo_id)
                  .group_by(f.field, f.period).subquery())
        q = select(f).join(newest, (f.field == newest.c.field) & (f.version == newest.c.v)
                           & f.period.is_not_distinct_from(newest.c.period)).where(f.ipo_id == ipo_id)
        return list(s.scalars(q.order_by(f.field, f.period)))

    def add_fields(self, fields: list[ExtractedField], reason: str) -> list[ExtractedField]:
        if not fields:
            return []
        ipo_id = fields[0].ipo_id
        with Session(self.engine) as s, s.begin():
            s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": FIELDS_LOCK_KEY})
            names = self._file_names(s, ipo_id)
            latest = {(r.field, r.period): _field(r, names) for r in self._latest_rows(s, ipo_id)}
            versioned = chain_versions(fields, latest, reason)
            s.add_all(_field_row(f) for f in versioned)
        return versioned

    def latest_fields(self, ipo_id: UUID) -> list[ExtractedField]:
        with Session(self.engine) as s:
            names = self._file_names(s, ipo_id)
            return [_field(r, names) for r in self._latest_rows(s, ipo_id)]

    def field_history(self, ipo_id: UUID, field_name: str, period: str | None) -> list[ExtractedField]:
        f = m.ExtractedField
        with Session(self.engine) as s:
            names = self._file_names(s, ipo_id)
            rows = s.scalars(select(f).where(f.ipo_id == ipo_id, f.field == field_name,
                                             f.period.is_not_distinct_from(period)).order_by(f.version))
            return [_field(r, names) for r in rows]

    def create_job(self, job: JobRecord) -> JobRecord:
        with Session(self.engine) as s, s.begin():
            s.add(m.ExtractionJob(**asdict(job)))
        return job

    def update_job(self, job_id: UUID, **changes: Any) -> JobRecord:
        with Session(self.engine) as s, s.begin():
            s.execute(update(m.ExtractionJob).where(m.ExtractionJob.id == job_id).values(**changes))
        return self.get_job(job_id)

    def get_job(self, job_id: UUID) -> JobRecord:
        with Session(self.engine) as s:
            row = s.get(m.ExtractionJob, job_id)
            if row is None:
                raise NotFound(f"job {job_id} not found")
            return _job(row)

    def list_jobs(self, ipo_id: UUID) -> list[JobRecord]:
        with Session(self.engine) as s:
            rows = s.scalars(select(m.ExtractionJob).where(m.ExtractionJob.ipo_id == ipo_id)
                             .order_by(m.ExtractionJob.created_at))
            return [_job(r) for r in rows]

    def add_inputs(self, rec: AnalystInputsRecord) -> AnalystInputsRecord:
        with Session(self.engine) as s, s.begin():
            s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": INPUTS_LOCK_KEY})
            prev = s.scalars(select(m.AnalystInputs).where(m.AnalystInputs.ipo_id == rec.ipo_id)
                             .order_by(m.AnalystInputs.version.desc()).limit(1)).first()
            rec = replace(rec, version=prev.version + 1 if prev else 1, supersedes_id=prev.id if prev else None)
            s.add(m.AnalystInputs(**asdict(rec)))
        return rec

    def latest_inputs(self, ipo_id: UUID) -> AnalystInputsRecord | None:
        with Session(self.engine) as s:
            row = s.scalars(select(m.AnalystInputs).where(m.AnalystInputs.ipo_id == ipo_id)
                            .order_by(m.AnalystInputs.version.desc()).limit(1)).first()
            return _inputs(row) if row else None

    def add_submission(self, sub: SubmissionRecord) -> SubmissionRecord:
        self.get_ipo(sub.ipo_id)
        with Session(self.engine) as s, s.begin():
            s.add(m.Submission(**{**asdict(sub), "preparers": list(sub.preparers)}))
        return sub

    def get_submission(self, submission_id: UUID) -> SubmissionRecord:
        with Session(self.engine) as s:
            row = s.get(m.Submission, submission_id)
            if row is None:
                raise NotFound(f"submission {submission_id} not found")
            return _submission(row)

    def latest_submission(self, ipo_id: UUID) -> SubmissionRecord | None:
        with Session(self.engine) as s:
            row = s.scalars(select(m.Submission).where(m.Submission.ipo_id == ipo_id)
                            .order_by(m.Submission.created_at.desc()).limit(1)).first()
            return _submission(row) if row else None

    def add_decision(self, dec: DecisionRecord) -> DecisionRecord:
        try:
            with Session(self.engine) as s, s.begin():
                s.add(m.Approval(id=dec.id, ipo_id=dec.ipo_id, entity="submission", entity_id=dec.submission_id,
                                 maker_id=dec.maker_id, checker_id=dec.checker_id, decision=dec.decision,
                                 reason=dec.reason, created_at=dec.created_at))
        except IntegrityError as exc:
            raise AlreadyDecided(f"submission {dec.submission_id} already has a decision") from exc
        return dec

    def decision_for(self, submission_id: UUID) -> DecisionRecord | None:
        with Session(self.engine) as s:
            row = s.scalars(select(m.Approval).where(m.Approval.entity == "submission",
                                                     m.Approval.entity_id == submission_id)).first()
            return _decision(row) if row else None

    def add_policy_confirmation(self, rec: PolicyConfirmationRecord) -> PolicyConfirmationRecord:
        try:
            with Session(self.engine) as s, s.begin():
                s.add(m.PolicyConfirmation(**asdict(rec)))
        except IntegrityError as exc:  # one confirmation per policy version, enforced by the unique index
            raise AlreadyDecided(f"policy {rec.policy_version} is already confirmed") from exc
        return rec

    def policy_confirmation(self, policy_version: str) -> PolicyConfirmationRecord | None:
        with Session(self.engine) as s:
            row = s.scalars(select(m.PolicyConfirmation)
                            .where(m.PolicyConfirmation.policy_version == policy_version)).first()
            return _confirmation(row) if row else None
