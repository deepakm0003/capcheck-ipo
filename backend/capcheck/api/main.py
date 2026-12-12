"""FastAPI application.

Routes: health and AI mode; IPOs; document upload (file registry); extraction jobs;
extracted fields with their evidence and version history; policy evaluation; audit check.
Authentication and roles are added with the review UI; until then the actor is recorded
from the X-CapCheck-User header and defaults to "analyst".
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from capcheck import __version__
from capcheck.audit.chain import AuditLog, verify_chain
from capcheck.config import get_settings
from capcheck.domain.records import ComplianceTest, Confidence, ExtractedField
from capcheck.extract.candidates import SPEC_FILES
from capcheck.ingest.scan import VirusScanner
from capcheck.ingest.storage import ObjectStore, document_keys
from capcheck.ingest.validate import UploadRejected, check_pdf
from capcheck.pipeline.jobs import dispatch
from capcheck.policy.engine import PolicyFacts, evaluate, load_policy
from capcheck.services import get_audit_log, get_repo, get_scanner, get_store
from capcheck.store.repo import DocumentRecord, DuplicateDocument, IPORecord, JobRecord, NotFound, Repository

app = FastAPI(
    title="CapCheck IPO",
    version=__version__,
    description="Evidence-grounded decision support for IPO notes. AI reads, code calculates, a person decides.",
)

RepoDep = Annotated[Repository, Depends(get_repo)]
StoreDep = Annotated[ObjectStore, Depends(get_store)]
AuditDep = Annotated[AuditLog, Depends(get_audit_log)]
ScannerDep = Annotated[VirusScanner, Depends(get_scanner)]


def current_user(x_capcheck_user: Annotated[str | None, Header()] = None) -> str:
    user = (x_capcheck_user or "analyst").strip()
    if len(user) > 64 or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        raise HTTPException(status_code=400, detail="invalid user identifier")
    return user


UserDep = Annotated[str, Depends(current_user)]


@app.exception_handler(NotFound)
async def not_found(_request: Request, exc: NotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/ai-mode")
def ai_mode() -> dict[str, str]:
    """Current AI kill-switch position: remote, local_only or deterministic_only."""
    return {"ai_mode": get_settings().ai_mode.value}


# --- IPOs ------------------------------------------------------------------------------


class Board(StrEnum):
    MAINBOARD = "mainboard"
    SME = "sme"


class IPOIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer_name: str = Field(min_length=2, max_length=300)
    board: Board = Board.MAINBOARD


class IPOOut(BaseModel):
    id: UUID
    issuer_name: str
    board: str
    created_by: str


def _ipo_out(i: IPORecord) -> IPOOut:
    return IPOOut(id=i.id, issuer_name=i.issuer_name, board=i.board, created_by=i.created_by)


@app.post("/api/ipos", response_model=IPOOut, status_code=201)
def create_ipo(body: IPOIn, repo: RepoDep, audit: AuditDep, user: UserDep) -> IPOOut:
    ipo = repo.create_ipo(IPORecord(issuer_name=body.issuer_name.strip(), board=body.board.value, created_by=user))
    audit.record(actor=user, role="analyst", action="ipo_created", entity="ipo", entity_id=str(ipo.id),
                 after={"issuer_name": ipo.issuer_name, "board": ipo.board})
    return _ipo_out(ipo)


@app.get("/api/ipos", response_model=list[IPOOut])
def list_ipos(repo: RepoDep) -> list[IPOOut]:
    return [_ipo_out(i) for i in repo.list_ipos()]


@app.get("/api/ipos/{ipo_id}", response_model=IPOOut)
def get_ipo(ipo_id: UUID, repo: RepoDep) -> IPOOut:
    return _ipo_out(repo.get_ipo(ipo_id))


# --- Documents (Task 1: file registry) ---------------------------------------------------


class DocType(StrEnum):
    RHP = "rhp"
    DRHP = "drhp"
    PRICE_BAND_AD = "price_band_ad"
    ABRIDGED_PROSPECTUS = "abridged_prospectus"
    ANCHOR_LETTER = "anchor_letter"
    POLICY = "investment_policy"
    EXPOSURE = "exposure_summary"
    MARKET_SNAPSHOT = "market_snapshot"
    PEER_DATA = "peer_data"
    SAMPLE_OUTPUT = "sample_output"
    OTHER = "other"


class Confidentiality(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"  # processed only by local models, never sent to an external API


class DocumentOut(BaseModel):
    id: UUID
    ipo_id: UUID
    file_name: str
    doc_type: str
    confidentiality: str
    sha256: str
    size_bytes: int
    page_count: int
    active_content_removed: list[str] = []
    warnings: list[str] = []


def _doc_out(d: DocumentRecord, **extra: Any) -> DocumentOut:
    return DocumentOut(id=d.id, ipo_id=d.ipo_id, file_name=d.file_name, doc_type=d.doc_type,
                       confidentiality=d.confidentiality, sha256=d.sha256, size_bytes=d.size_bytes,
                       page_count=d.page_count, **extra)


def _safe_name(name: str | None) -> str:
    base = (name or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(c for c in base if c.isalnum() or c in " ._-()")[:200].strip()
    return cleaned or "upload.pdf"


@app.post("/api/ipos/{ipo_id}/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    ipo_id: UUID,
    file: Annotated[UploadFile, File()],
    doc_type: Annotated[DocType, Form()],
    confidentiality: Annotated[Confidentiality, Form()],
    repo: RepoDep, store: StoreDep, audit: AuditDep, scanner: ScannerDep, user: UserDep,
) -> DocumentOut:
    repo.get_ipo(ipo_id)
    s = get_settings()
    max_bytes = s.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never read more than the limit allows
    try:
        checked = check_pdf(data, max_bytes=max_bytes, max_pages=s.max_pdf_pages, scanner=scanner)
    except UploadRejected as exc:
        audit.record(actor=user, role="analyst", action="upload_rejected", entity="ipo", entity_id=str(ipo_id),
                     after={"reason": str(exc), "file_name": _safe_name(file.filename)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    original_key, sanitised_key = document_keys(checked.sha256)
    doc = DocumentRecord(ipo_id=ipo_id, file_name=_safe_name(file.filename), doc_type=doc_type.value,
                         confidentiality=confidentiality.value, sha256=checked.sha256, size_bytes=checked.size_bytes,
                         page_count=checked.page_count, original_key=original_key, sanitised_key=sanitised_key,
                         uploaded_by=user)
    store.put(original_key, data)
    store.put(sanitised_key, checked.sanitised_pdf)
    try:
        repo.add_document(doc)
    except DuplicateDocument as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    out = _doc_out(doc, active_content_removed=list(checked.active_content), warnings=list(checked.warnings))
    audit.record(actor=user, role="analyst", action="document_uploaded", entity="document", entity_id=str(doc.id),
                 after=out.model_dump(mode="json"))
    return out


@app.get("/api/ipos/{ipo_id}/documents", response_model=list[DocumentOut])
def list_documents(ipo_id: UUID, repo: RepoDep) -> list[DocumentOut]:
    repo.get_ipo(ipo_id)
    return [_doc_out(d) for d in repo.list_documents(ipo_id)]


# --- Extraction ------------------------------------------------------------------------------


class JobOut(BaseModel):
    id: UUID
    ipo_id: UUID
    document_id: UUID
    status: str
    summary: dict[str, Any] | None
    error: str | None


def _job_out(j: JobRecord) -> JobOut:
    return JobOut(id=j.id, ipo_id=j.ipo_id, document_id=j.document_id, status=j.status, summary=j.summary,
                  error=j.error)


@app.post("/api/documents/{document_id}/extract", response_model=JobOut, status_code=202)
def start_extraction(document_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: UserDep) -> JobOut:
    doc = repo.get_document(document_id)
    if doc.doc_type not in SPEC_FILES:
        raise HTTPException(status_code=422, detail=f"no extraction is defined for {doc.doc_type} documents")
    job = repo.create_job(JobRecord(ipo_id=doc.ipo_id, document_id=doc.id, requested_by=user))
    audit.record(actor=user, role="analyst", action="extraction_requested", entity="document",
                 entity_id=str(doc.id), after={"job_id": str(job.id)})
    dispatch(job.id, repo=repo, store=store, audit=audit)
    return _job_out(repo.get_job(job.id))


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: UUID, repo: RepoDep) -> JobOut:
    return _job_out(repo.get_job(job_id))


class FieldsOut(BaseModel):
    ipo_id: UUID
    counts: dict[str, int]
    fields: list[ExtractedField]


@app.get("/api/ipos/{ipo_id}/fields", response_model=FieldsOut)
def list_fields(ipo_id: UUID, repo: RepoDep, confidence: Confidence | None = None) -> FieldsOut:
    repo.get_ipo(ipo_id)
    fields = repo.latest_fields(ipo_id)
    counts = {c.value: sum(1 for f in fields if f.confidence is c) for c in Confidence}
    if confidence:
        fields = [f for f in fields if f.confidence is confidence]
    return FieldsOut(ipo_id=ipo_id, counts=counts, fields=fields)


@app.get("/api/ipos/{ipo_id}/fields/{field_name}/history", response_model=list[ExtractedField])
def field_history(ipo_id: UUID, field_name: str, repo: RepoDep, period: str | None = None) -> list[ExtractedField]:
    repo.get_ipo(ipo_id)
    history = repo.field_history(ipo_id, field_name, period)
    if not history:
        raise HTTPException(status_code=404, detail="no such field for this IPO and period")
    return history


# --- Policy --------------------------------------------------------------------------------


class PolicyFactsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: str | None = None
    rating_outlook: str | None = None
    market_cap_crore: Decimal | None = None
    free_float_pct: Decimal | None = None
    annual_pat_crore: dict[str, Decimal] = {}
    stub_pat_crore: dict[str, Decimal] = {}
    post_issue_shares: Decimal | None = None
    price: Decimal | None = None
    bank_existing_shares: Decimal | None = None
    proposed_allotment_crore: Decimal | None = None
    group_existing_exposure_crore: Decimal | None = None
    acquisition_price: Decimal | None = None
    current_price: Decimal | None = None


class PolicyResultOut(BaseModel):
    policy_version: str
    conclusion: str
    binding_rule: str | None
    tests: list[ComplianceTest]


@app.post("/api/ipos/{ipo_id}/policy/evaluate", response_model=PolicyResultOut)
def evaluate_policy(ipo_id: UUID, facts: PolicyFactsIn, audit: AuditDep, user: UserDep) -> PolicyResultOut:
    policy = load_policy()
    result = evaluate(ipo_id, PolicyFacts(**facts.model_dump()), policy)
    audit.record(actor=user, role="analyst", action="policy_evaluated", entity="ipo", entity_id=str(ipo_id),
                 after={"conclusion": result.conclusion}, version=1)
    return PolicyResultOut(policy_version=policy.version, conclusion=result.conclusion,
                           binding_rule=result.binding_rule, tests=result.tests)


# --- Audit ---------------------------------------------------------------------------------


@app.get("/api/audit/verify")
def audit_verify(audit: AuditDep) -> dict:
    result = verify_chain(audit.store.all())
    return {"ok": result.ok, "checked": result.checked, "first_bad_seq": result.first_bad_seq,
            "reason": result.reason}
