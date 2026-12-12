"""Repository: one interface over storage, with an in-memory version for tests and local
runs and a PostgreSQL version for real deployments.

Evidence is append-only. Re-running extraction writes a new version of each field that
points to the one it replaces; nothing is updated or deleted.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

from capcheck.domain.records import ExtractedField


class DuplicateDocument(ValueError):
    def __init__(self, existing: DocumentRecord):
        super().__init__(f"this file is already registered for the IPO as {existing.file_name}")
        self.existing = existing


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class IPORecord:
    issuer_name: str
    board: str  # mainboard | sme
    created_by: str
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class DocumentRecord:
    ipo_id: UUID
    file_name: str
    doc_type: str
    confidentiality: str
    sha256: str
    size_bytes: int
    page_count: int
    original_key: str
    sanitised_key: str | None
    uploaded_by: str
    source_owner: str = "issuer"
    version_date: str | None = None
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class JobRecord:
    ipo_id: UUID
    document_id: UUID
    requested_by: str
    status: str = "queued"  # queued | running | done | failed
    summary: dict[str, Any] | None = None
    error: str | None = None
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None


class Repository(Protocol):
    def create_ipo(self, ipo: IPORecord) -> IPORecord: ...
    def get_ipo(self, ipo_id: UUID) -> IPORecord: ...
    def list_ipos(self) -> list[IPORecord]: ...
    def add_document(self, doc: DocumentRecord) -> DocumentRecord: ...
    def get_document(self, document_id: UUID) -> DocumentRecord: ...
    def list_documents(self, ipo_id: UUID) -> list[DocumentRecord]: ...
    def add_fields(self, fields: list[ExtractedField], reason: str) -> list[ExtractedField]: ...
    def latest_fields(self, ipo_id: UUID) -> list[ExtractedField]: ...
    def field_history(self, ipo_id: UUID, field_name: str, period: str | None) -> list[ExtractedField]: ...
    def create_job(self, job: JobRecord) -> JobRecord: ...
    def update_job(self, job_id: UUID, **changes: Any) -> JobRecord: ...
    def get_job(self, job_id: UUID) -> JobRecord: ...


def chain_versions(new: list[ExtractedField], latest: dict[tuple[str, str | None], ExtractedField],
                   reason: str) -> list[ExtractedField]:
    """Give each new field the next version number and link it to the value it supersedes."""
    out = []
    for f in new:
        prev = latest.get((f.field, f.period))
        if prev is None:
            out.append(f.model_copy(update={"version": 1, "supersedes_id": None}))
        else:
            out.append(f.model_copy(update={"version": prev.version + 1, "supersedes_id": prev.id,
                                            "reason": f.reason or reason}))
    return out


class InMemoryRepository:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.ipos: dict[UUID, IPORecord] = {}
        self.documents: dict[UUID, DocumentRecord] = {}
        self.fields: list[ExtractedField] = []
        self.jobs: dict[UUID, JobRecord] = {}

    def create_ipo(self, ipo: IPORecord) -> IPORecord:
        self.ipos[ipo.id] = ipo
        return ipo

    def get_ipo(self, ipo_id: UUID) -> IPORecord:
        try:
            return self.ipos[ipo_id]
        except KeyError:
            raise NotFound(f"IPO {ipo_id} not found") from None

    def list_ipos(self) -> list[IPORecord]:
        return sorted(self.ipos.values(), key=lambda i: i.created_at, reverse=True)

    def add_document(self, doc: DocumentRecord) -> DocumentRecord:
        self.get_ipo(doc.ipo_id)
        with self._lock:
            for existing in self.documents.values():
                if existing.ipo_id == doc.ipo_id and existing.sha256 == doc.sha256:
                    raise DuplicateDocument(existing)
            self.documents[doc.id] = doc
        return doc

    def get_document(self, document_id: UUID) -> DocumentRecord:
        try:
            return self.documents[document_id]
        except KeyError:
            raise NotFound(f"document {document_id} not found") from None

    def list_documents(self, ipo_id: UUID) -> list[DocumentRecord]:
        return [d for d in self.documents.values() if d.ipo_id == ipo_id]

    def _latest(self, ipo_id: UUID) -> dict[tuple[str, str | None], ExtractedField]:
        latest: dict[tuple[str, str | None], ExtractedField] = {}
        for f in self.fields:
            if f.ipo_id == ipo_id:
                key = (f.field, f.period)
                if key not in latest or f.version > latest[key].version:
                    latest[key] = f
        return latest

    def add_fields(self, fields: list[ExtractedField], reason: str) -> list[ExtractedField]:
        if not fields:
            return []
        with self._lock:
            versioned = chain_versions(fields, self._latest(fields[0].ipo_id), reason)
            self.fields.extend(versioned)
        return versioned

    def latest_fields(self, ipo_id: UUID) -> list[ExtractedField]:
        return sorted(self._latest(ipo_id).values(), key=lambda f: (f.field, f.period or ""))

    def field_history(self, ipo_id: UUID, field_name: str, period: str | None) -> list[ExtractedField]:
        return sorted((f for f in self.fields if f.ipo_id == ipo_id and f.field == field_name
                       and f.period == period), key=lambda f: f.version)

    def create_job(self, job: JobRecord) -> JobRecord:
        self.jobs[job.id] = job
        return job

    def update_job(self, job_id: UUID, **changes: Any) -> JobRecord:
        with self._lock:
            job = replace(self.get_job(job_id), **changes)
            self.jobs[job_id] = job
        return job

    def get_job(self, job_id: UUID) -> JobRecord:
        try:
            return self.jobs[job_id]
        except KeyError:
            raise NotFound(f"job {job_id} not found") from None
