"""FastAPI application.

Routes: health and AI mode; IPOs; document upload (file registry); extraction jobs;
extracted fields with their evidence and version history; policy evaluation; audit check.
Every /api route except sign-in and the AI-mode badge needs a session; writes are limited by
role (maker, checker, admin; see capcheck.auth). State-changing requests must carry
X-Requested-With: capcheck, which a cross-site form or image cannot send.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from capcheck import __version__
from capcheck.api.dashboard import router as dashboard_router
from capcheck.api.deps import (
    CSRF_HEADER,
    CSRF_VALUE,
    SAFE_METHODS,
    SESSION_COOKIE,
    AdminDep,
    AuditDep,
    CheckerDep,
    CheckpointsDep,
    MakerDep,
    PreparerOrCheckerDep,
    RepoDep,
    ScannerDep,
    StoreDep,
    UserDep,
    UsersDep,
    secret,
)
from capcheck.api.learning import router as learning_router
from capcheck.api.review import current_approval
from capcheck.api.review import router as review_router
from capcheck.audit.chain import verify_chain
from capcheck.auth import NAME_RE, LoginThrottle, issue_token
from capcheck.config import check_settings, get_settings
from capcheck.domain.records import (
    AuditEvent,
    CalculatedMetric,
    ComplianceTest,
    Confidence,
    Criticality,
    ExtractedField,
    ValidationStatus,
)
from capcheck.engine.allotment import (
    AllotmentPlan,
    LimitResult,
    LimitsBook,
    evaluate_limits,
    plan_allotment,
    subscription_status,
)
from capcheck.engine.anchor import AnchorAnalysis, analyse_anchor
from capcheck.engine.band import PriceBand, build_band
from capcheck.engine.track_record import TrackRecord, opening_day, track_record
from capcheck.engine.valuation import Valuation, analyse_valuation
from capcheck.engine.working import Working, build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.extract.candidates import SPEC_FILES
from capcheck.ingest.storage import document_keys
from capcheck.ingest.validate import UploadRejected, check_pdf
from capcheck.note.builder import build_note
from capcheck.note.committee import build_committee_note
from capcheck.note.committee_docx import build_committee_docx
from capcheck.note.docx_export import build_note_docx
from capcheck.note.model import ICNote
from capcheck.note.names import METRICS
from capcheck.pipeline.classify import Classification, classify
from capcheck.pipeline.jobs import dispatch, dispatch_many
from capcheck.pipeline.links import LinkRefused, fetch_pdf
from capcheck.policy.engine import Policy, PolicyFacts, PolicyResult, capacity, confirm, evaluate, load_policy
from capcheck.policy.limits import cme_limits
from capcheck.review import open_items, reviewed_by_person
from capcheck.services import get_audit_log, get_repo, get_scanner, get_store  # noqa: F401  (tests override these)
from capcheck.store.repo import (
    AlreadyDecided,
    AnalystInputsRecord,
    DocumentRecord,
    DuplicateDocument,
    IPORecord,
    JobRecord,
    NotFound,
    PolicyConfirmationRecord,
    Repository,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    check_settings(get_settings())
    yield


app = FastAPI(
    title="CapCheck IPO",
    version=__version__,
    description="Evidence-grounded decision support for IPO notes. AI reads, code calculates, a person decides.",
    lifespan=lifespan,
)

login_throttle = LoginThrottle()  # per user name and address
address_throttle = LoginThrottle(max_failures=20)  # per address, across user names
app.include_router(review_router)
app.include_router(learning_router)
app.include_router(dashboard_router)


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Set even when the API runs without the reverse proxy. API data is bank-internal: never cached."""
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    if (request.method not in SAFE_METHODS and request.url.path.startswith("/api/")
            and request.headers.get(CSRF_HEADER) != CSRF_VALUE):
        return JSONResponse(status_code=403, content={"detail": "missing X-Requested-With: capcheck header"})
    return await call_next(request)


@app.exception_handler(NotFound)
async def not_found(_request: Request, exc: NotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/ai-mode")
def ai_mode() -> dict[str, Any]:
    """Current AI kill-switch position (remote, local_only or deterministic_only) and what is
    configured behind it. Never returns a key."""
    s = get_settings()
    return {"ai_mode": s.ai_mode.value, "remote_model": s.openai_model if s.openai_api_key else None,
            "local_model": s.ollama_model if s.ollama_url else None, "label_check": s.ai_label_check,
            "max_tokens_per_ipo": s.llm_max_tokens_per_ipo, "virus_scan": bool(s.clamd_host),
            "max_upload_mb": s.max_upload_mb, "max_pdf_pages": s.max_pdf_pages,
            "rule": "public documents may use the remote model; internal and confidential stay local"}


# --- Sign-in ---------------------------------------------------------------------------------


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class MeOut(BaseModel):
    name: str
    role: str


@app.post("/api/auth/login", response_model=MeOut)
def login(body: LoginIn, request: Request, response: Response, users: UsersDep, audit: AuditDep) -> MeOut:
    """Failed sign-ins are counted per user name from one address, and per address across all
    names: someone guessing passwords is stopped, but cannot lock a colleague out from elsewhere."""
    name = body.username.strip().lower()
    actor = name if NAME_RE.match(name) else "unknown"
    ip = request.client.host if request.client else "unknown"
    key = f"{name}|{ip}"
    if login_throttle.locked(key) or address_throttle.locked(ip):
        audit.record(actor=actor, role="none", action="login_locked", entity="user", entity_id=actor,
                     after={"address": ip})
        raise HTTPException(status_code=429, detail="too many failed sign-ins; try again in 15 minutes")
    user = users.authenticate(name, body.password)
    if user is None:
        login_throttle.failed(key)
        address_throttle.failed(ip)
        audit.record(actor=actor, role="none", action="login_failed", entity="user", entity_id=actor,
                     after={"address": ip})
        raise HTTPException(status_code=401, detail="wrong user name or password")
    login_throttle.succeeded(key)
    s = get_settings()
    response.set_cookie(SESSION_COOKIE, issue_token(user, secret(), s.session_ttl_minutes * 60),
                        max_age=s.session_ttl_minutes * 60, httponly=True, secure=s.cookie_secure,
                        samesite="strict", path="/")
    audit.record(actor=user.name, role=user.role.value, action="login", entity="user", entity_id=user.name)
    return MeOut(name=user.name, role=user.role.value)


@app.post("/api/auth/logout", status_code=204)
def logout(response: Response, user: UserDep, audit: AuditDep) -> Response:
    audit.record(actor=user.name, role=user.role.value, action="logout", entity="user", entity_id=user.name)
    out = Response(status_code=204)
    out.delete_cookie(SESSION_COOKIE, path="/", secure=get_settings().cookie_secure, httponly=True,
                      samesite="strict")
    return out


def _demo_users(users: Any) -> list[MeOut]:
    names = [n.strip().lower() for n in get_settings().demo_users.split(",") if n.strip()]
    found = [users.get(n) for n in names]
    return [MeOut(name=u.name, role=u.role.value) for u in found
            if u is not None and u.role.value in ("maker", "checker")]


@app.get("/api/auth/demo", response_model=list[MeOut])
def demo_accounts(users: UsersDep) -> list[MeOut]:
    """Accounts the sign-in page may open with one click. Empty unless CAPCHECK_DEMO_USERS is set."""
    return _demo_users(users)


class DemoLoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=100)


@app.post("/api/auth/demo", response_model=MeOut)
def demo_login(body: DemoLoginIn, response: Response, users: UsersDep, audit: AuditDep) -> MeOut:
    """Sign in as a listed demonstration account without a password. Recorded like any sign-in,
    marked as a demo sign-in, so the audit trail shows it."""
    name = body.username.strip().lower()
    match = next((u for u in _demo_users(users) if u.name == name), None)
    if match is None:
        raise HTTPException(status_code=403, detail="one-click sign-in is not available for this account")
    s = get_settings()
    user = users.get(name)
    response.set_cookie(SESSION_COOKIE, issue_token(user, secret(), s.session_ttl_minutes * 60),
                        max_age=s.session_ttl_minutes * 60, httponly=True, secure=s.cookie_secure,
                        samesite="strict", path="/")
    audit.record(actor=user.name, role=user.role.value, action="login", entity="user", entity_id=user.name,
                 reason="demo sign-in (no password)")
    return match


@app.get("/api/auth/me", response_model=MeOut)
def me(user: UserDep) -> MeOut:
    return MeOut(name=user.name, role=user.role.value)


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
def create_ipo(body: IPOIn, repo: RepoDep, audit: AuditDep, user: MakerDep) -> IPOOut:
    ipo = repo.create_ipo(IPORecord(issuer_name=body.issuer_name.strip(), board=body.board.value, created_by=user.name))
    audit.record(actor=user.name, role=user.role.value, action="ipo_created", entity="ipo", entity_id=str(ipo.id),
                 after={"issuer_name": ipo.issuer_name, "board": ipo.board})
    return _ipo_out(ipo)


class IPONameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer_name: str = Field(min_length=2, max_length=300)


@app.patch("/api/ipos/{ipo_id}", response_model=IPOOut)
def rename_ipo(ipo_id: UUID, body: IPONameIn, repo: RepoDep, audit: AuditDep, user: MakerDep) -> IPOOut:
    """Correct the company name, for example to the one printed on a linked RHP's cover. Recorded in
    the audit log with the old name; the documents and values are not touched."""
    before = repo.get_ipo(ipo_id).issuer_name
    ipo = repo.rename_ipo(ipo_id, body.issuer_name.strip())
    audit.record(actor=user.name, role=user.role.value, action="ipo_renamed", entity="ipo", entity_id=str(ipo_id),
                 before={"issuer_name": before}, after={"issuer_name": ipo.issuer_name})
    return _ipo_out(ipo)


@app.get("/api/ipos", response_model=list[IPOOut])
def list_ipos(repo: RepoDep, _user: UserDep) -> list[IPOOut]:
    return [_ipo_out(i) for i in repo.list_ipos()]


@app.get("/api/ipos/{ipo_id}", response_model=IPOOut)
def get_ipo(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> IPOOut:
    return _ipo_out(repo.get_ipo(ipo_id))


# --- Documents (Task 1: file registry) ---------------------------------------------------


class DocType(StrEnum):
    RHP = "rhp"
    DRHP = "drhp"
    PRICE_BAND_AD = "price_band_ad"
    ABRIDGED_PROSPECTUS = "abridged_prospectus"
    ANCHOR_LETTER = "anchor_letter"
    NSE_POST_ANCHOR = "nse_post_anchor"  # NSE security parameters (post anchor) or issue information snapshot
    NSE_PRE_ANCHOR = "nse_pre_anchor"  # NSE security parameters (pre anchor): kept as evidence
    NSE_RATIOS = "nse_ratios"  # NSE ratios / basis of issue price: kept as evidence
    NSE_BID_DETAILS = "nse_bid_details"  # NSE bid details page saved while the issue is open: subscription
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
    source_url: str | None = None
    retrieved_at: datetime | None = None
    active_content_removed: list[str] = []
    warnings: list[str] = []
    classified: Classification | None = None  # set when CapCheck chose the type from the file's own text


def _doc_out(d: DocumentRecord, **extra: Any) -> DocumentOut:
    return DocumentOut(id=d.id, ipo_id=d.ipo_id, file_name=d.file_name, doc_type=d.doc_type,
                       confidentiality=d.confidentiality, sha256=d.sha256, size_bytes=d.size_bytes,
                       page_count=d.page_count, source_url=d.source_url, retrieved_at=d.retrieved_at, **extra)


def _safe_name(name: str | None) -> str:
    base = (name or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(c for c in base if c.isalnum() or c in " ._-()")[:200].strip()
    return cleaned or "upload.pdf"


def _ingest(ipo_id: UUID, data: bytes, file_name: str, doc_type: DocType | None, confidentiality: Confidentiality,
            *, repo: Repository, store, audit, scanner, user, source_url: str | None = None,
            retrieved_at: datetime | None = None) -> DocumentOut:
    """The checks every document passes, uploaded or downloaded from a link: size and page
    limits, virus scan, active content removed. With no type given, the file's own opening
    pages decide it (capcheck.pipeline.classify); an unsure guess is flagged for the person."""
    s = get_settings()
    try:
        checked = check_pdf(data, max_bytes=s.max_upload_mb * 1024 * 1024, max_pages=s.max_pdf_pages,
                            scanner=scanner)
    except UploadRejected as exc:
        audit.record(actor=user.name, role=user.role.value, action="upload_rejected", entity="ipo",
                     entity_id=str(ipo_id), after={"reason": str(exc), "file_name": file_name,
                                                   "source_url": source_url})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    classified = None
    if doc_type is None:
        classified = classify(checked.sanitised_pdf, file_name)
        doc_type = DocType(classified.doc_type)
    original_key, sanitised_key = document_keys(checked.sha256)
    doc = DocumentRecord(ipo_id=ipo_id, file_name=file_name, doc_type=doc_type.value,
                         confidentiality=confidentiality.value, sha256=checked.sha256, size_bytes=checked.size_bytes,
                         page_count=checked.page_count, original_key=original_key, sanitised_key=sanitised_key,
                         uploaded_by=user.name, source_url=source_url, retrieved_at=retrieved_at)
    store.put(original_key, data)
    store.put(sanitised_key, checked.sanitised_pdf)
    try:
        repo.add_document(doc)
    except DuplicateDocument as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    out = _doc_out(doc, active_content_removed=list(checked.active_content), warnings=list(checked.warnings),
                   classified=classified)
    audit.record(actor=user.name, role=user.role.value, action="document_uploaded", entity="document",
                 entity_id=str(doc.id), after=out.model_dump(mode="json"))
    return out


@app.post("/api/ipos/{ipo_id}/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    ipo_id: UUID,
    file: Annotated[UploadFile, File()],
    confidentiality: Annotated[Confidentiality, Form()],
    repo: RepoDep, store: StoreDep, audit: AuditDep, scanner: ScannerDep, user: MakerDep,
    doc_type: Annotated[DocType | None, Form()] = None,
    source_url: Annotated[str | None, Form(max_length=2000)] = None,
    retrieved_at: Annotated[datetime | None, Form()] = None,
) -> DocumentOut:
    """Upload a PDF. Leave doc_type out to let CapCheck read the type from the file. A file
    downloaded by hand (NSE) can carry the link it came from and when it was downloaded."""
    repo.get_ipo(ipo_id)
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never read more than the limit allows
    url = (source_url or "").strip() or None
    if url and urlsplit(url).scheme not in ("https", "http"):
        raise HTTPException(status_code=422, detail="the source link must be a web address")
    when = retrieved_at or (datetime.now(UTC) if url else None)
    # Checking, cleaning and storing a large PDF takes seconds: off the event loop, so other
    # requests are not held up meanwhile.
    return await run_in_threadpool(_ingest, ipo_id, data, _safe_name(file.filename), doc_type, confidentiality,
                                   repo=repo, store=store, audit=audit, scanner=scanner, user=user,
                                   source_url=url, retrieved_at=when)


@app.post("/api/ipos/{ipo_id}/documents/classify", response_model=Classification)
async def classify_document(ipo_id: UUID, file: Annotated[UploadFile, File()], repo: RepoDep,
                            _user: MakerDep) -> Classification:
    """What type a PDF is, from its opening pages, without storing it. Stored documents cannot be
    changed, so an unsure guess is put to the person before the upload, not after."""
    repo.get_ipo(ipo_id)
    return await _classify_upload(file)


@app.post("/api/documents/classify", response_model=Classification)
async def classify_before_ipo(file: Annotated[UploadFile, File()], _user: MakerDep) -> Classification:
    """The quick check: what type a PDF is and which company it names, before any IPO exists.
    Nothing is stored; the IPO is created, named from the offer document, when the maker asks
    for the results."""
    return await _classify_upload(file)


async def _classify_upload(file: UploadFile) -> Classification:
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status_code=422, detail=f"the file is larger than the {max_bytes // 1048576} MB limit")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="this is not a PDF file")
    try:
        return await run_in_threadpool(classify, data, _safe_name(file.filename))
    except Exception as exc:  # noqa: BLE001 - a damaged file is reported, the upload checks say why
        raise HTTPException(status_code=422, detail="the PDF could not be opened") from exc


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=2000)
    confidentiality: Confidentiality = Confidentiality.PUBLIC
    doc_type: DocType | None = None


@app.post("/api/ipos/{ipo_id}/documents/from-link", response_model=DocumentOut, status_code=201)
def document_from_link(ipo_id: UUID, body: LinkIn, repo: RepoDep, store: StoreDep, audit: AuditDep,
                       scanner: ScannerDep, user: MakerDep) -> DocumentOut:
    """Download one public PDF from a link (SEBI, BSE, the issuer) and check it like an upload.
    NSE links are refused with manual=true: NSE blocks automated downloads."""
    repo.get_ipo(ipo_id)
    if not get_settings().link_downloads:
        raise HTTPException(status_code=422, detail={"message": "downloads from links are switched off here; "
                                                                "download the file and upload it", "manual": True})
    try:
        got = fetch_pdf(body.url, max_bytes=get_settings().max_upload_mb * 1024 * 1024)
    except LinkRefused as exc:
        audit.record(actor=user.name, role=user.role.value, action="link_refused", entity="ipo",
                     entity_id=str(ipo_id), after={"url": body.url, "reason": str(exc)})
        raise HTTPException(status_code=422, detail={"message": str(exc), "manual": exc.manual}) from exc
    except httpx.HTTPError as exc:
        detail = {"message": "the site could not be reached; download the file in a browser and upload it",
                  "manual": True}
        raise HTTPException(status_code=422, detail=detail) from exc
    return _ingest(ipo_id, got.data, _safe_name(got.file_name), body.doc_type, body.confidentiality, repo=repo,
                   store=store, audit=audit, scanner=scanner, user=user, source_url=got.url,
                   retrieved_at=datetime.now(UTC))


@app.get("/api/ipos/{ipo_id}/documents", response_model=list[DocumentOut])
def list_documents(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> list[DocumentOut]:
    repo.get_ipo(ipo_id)
    return [_doc_out(d) for d in repo.list_documents(ipo_id)]


@app.get("/api/documents/{document_id}/file", response_class=Response,
         responses={200: {"content": {"application/pdf": {}}}})
def document_file(document_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: UserDep) -> Response:
    """The sanitised copy for the PDF viewer (active content removed at upload). The original is
    never served. Each opening is audited, so who looked at which document is on record."""
    doc = repo.get_document(document_id)
    if not doc.sanitised_key:
        raise HTTPException(status_code=409, detail="this document has no sanitised copy to show")
    data = store.get(doc.sanitised_key)
    audit.record(actor=user.name, role=user.role.value, action="document_opened", entity="document",
                 entity_id=str(doc.id), after={"ipo_id": str(doc.ipo_id), "file_name": doc.file_name})
    return Response(content=data, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{doc.file_name}"',
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "sandbox",
        "X-Content-Type-Options": "nosniff"})


# --- Extraction ------------------------------------------------------------------------------


class JobOut(BaseModel):
    id: UUID
    ipo_id: UUID
    document_id: UUID
    status: str
    summary: dict[str, Any] | None
    error: str | None


def _job_out(j: JobRecord) -> JobOut:
    summary = {k: v for k, v in j.summary.items() if k != "label_map"} if j.summary else None  # internal hand-over
    return JobOut(id=j.id, ipo_id=j.ipo_id, document_id=j.document_id, status=j.status, summary=summary,
                  error=j.error)


@app.post("/api/documents/{document_id}/extract", response_model=JobOut, status_code=202)
def start_extraction(document_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: MakerDep) -> JobOut:
    doc = repo.get_document(document_id)
    if doc.doc_type not in SPEC_FILES:
        raise HTTPException(status_code=422, detail=f"no extraction is defined for {doc.doc_type} documents")
    job = repo.create_job(JobRecord(ipo_id=doc.ipo_id, document_id=doc.id, requested_by=user.name))
    audit.record(actor=user.name, role=user.role.value, action="extraction_requested", entity="document",
                 entity_id=str(doc.id), after={"job_id": str(job.id)})
    dispatch(job.id, repo=repo, store=store, audit=audit)
    return _job_out(repo.get_job(job.id))


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: UUID, repo: RepoDep, _user: UserDep) -> JobOut:
    return _job_out(repo.get_job(job_id))


# --- One step: read every document, then the results ------------------------------------

# The order documents are read in. Each is cross-checked against those read before it, so the
# RHP comes first and the exchange's sheets last.
# The abridged prospectus comes after the RHP it summarises, so its figures are checked against it.
RUN_ORDER = ("rhp", "drhp", "abridged_prospectus", "price_band_ad", "anchor_letter", "nse_post_anchor",
             "nse_bid_details", "market_snapshot")
ACTIVE = ("queued", "running", "done")


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    again: bool = False  # read documents that were already read


class RunOut(BaseModel):
    jobs: list[JobOut]
    skipped: list[dict[str, str]]


@app.post("/api/ipos/{ipo_id}/run", response_model=RunOut, status_code=202)
def run_everything(ipo_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: MakerDep,
                   body: Annotated[RunIn | None, Body()] = None) -> RunOut:
    """Read every readable document not read yet, in RUN_ORDER, one after another. The calculations,
    policy checks, allotment, limits and IC note follow from the values, so the results are ready
    when the last document is read; what is left is the review of values no check could settle."""
    repo.get_ipo(ipo_id)
    again = bool(body and body.again)
    latest: dict[UUID, JobRecord] = {}
    for j in repo.list_jobs(ipo_id):
        latest[j.document_id] = j
    docs = sorted(repo.list_documents(ipo_id), key=lambda d: d.created_at)
    to_read, skipped = [], []
    for kind in RUN_ORDER:
        for d in (x for x in docs if x.doc_type == kind):
            prev = latest.get(d.id)
            if prev and prev.status in ACTIVE and not again:
                skipped.append({"document_id": str(d.id), "file_name": d.file_name, "why": f"already {prev.status}"})
            else:
                to_read.append(d)
    for d in docs:
        if d.doc_type not in SPEC_FILES:
            skipped.append({"document_id": str(d.id), "file_name": d.file_name,
                            "why": "kept as evidence; CapCheck does not read values from this type"})
    jobs = [repo.create_job(JobRecord(ipo_id=ipo_id, document_id=d.id, requested_by=user.name)) for d in to_read]
    audit.record(actor=user.name, role=user.role.value, action="run_requested", entity="ipo", entity_id=str(ipo_id),
                 after={"documents": [d.file_name for d in to_read], "again": again})
    if jobs:
        dispatch_many([j.id for j in jobs], repo=repo, store=store, audit=audit)
    return RunOut(jobs=[_job_out(repo.get_job(j.id)) for j in jobs], skipped=skipped)


@app.get("/api/ipos/{ipo_id}/jobs", response_model=list[JobOut])
def list_jobs(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> list[JobOut]:
    """The latest reading of each document."""
    repo.get_ipo(ipo_id)
    latest: dict[UUID, JobRecord] = {}
    for j in repo.list_jobs(ipo_id):
        latest[j.document_id] = j
    return [_job_out(j) for j in latest.values()]


class NeededDoc(BaseModel):
    doc_type: str
    label: str
    required: bool
    have: bool
    how: str


# What the working needs, and where the analyst gets each. NSE files are downloaded by hand.
NEEDED_DOCS: list[tuple[str, str, bool, str]] = [
    ("rhp", "Red herring prospectus", True, "SEBI, BSE or NSE: the RHP filed with the Registrar of Companies"),
    ("price_band_ad", "Price band advertisement", True, "The issuer's or a lead manager's website, or SEBI"),
    ("anchor_letter", "Anchor allocation letter", False,
     "The exchanges' corporate announcements on the day before the issue opens"),
    ("nse_post_anchor", "NSE security parameters (post anchor) or issue information", False,
     "NSE issue page: download in a browser and upload, with the link (NSE blocks automated downloads)"),
    ("nse_pre_anchor", "NSE security parameters (pre anchor)", False,
     "NSE issue page, 'Security Parameters (Pre Anchor)': download in a browser and upload"),
    ("nse_ratios", "NSE ratios / basis of issue price", False,
     "NSE issue page: download in a browser and upload"),
    ("nse_bid_details", "NSE bid details (subscription so far)", False,
     "NSE issue page, Bid Details tab, while the issue is open: print it to PDF and upload it with the link; "
     "upload a newer copy to update the actual subscription"),
]


class ResultsOut(BaseModel):
    """Everything the one-step flow ends on: what was read, what is still needed, the answer, and
    what a person must still confirm."""

    documents: list[DocumentOut]
    jobs: list[JobOut]
    running: int
    needed: list[NeededDoc]
    counts: dict[str, int]
    open_items: int
    open_critical: int
    conflicts: int
    conflicts_suggested: int
    inputs_missing: list[str]
    conclusion: str | None
    binding_rule: str | None
    tests: list[ComplianceTest]
    approval: str


INPUTS_NEEDED = {"rating": "Credit rating", "limits_book": "Limits book (the bank's exposure figures)",
                 "application_crore": "Application amount"}


@app.get("/api/ipos/{ipo_id}/results", response_model=ResultsOut)
def results(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> ResultsOut:
    repo.get_ipo(ipo_id)
    docs = repo.list_documents(ipo_id)
    jobs = list_jobs(ipo_id, repo, _user)
    fields = repo.latest_fields(ipo_id)
    have = {d.doc_type for d in docs}
    opened = open_items(fields)
    conflicts = [f for f in fields if f.status is ValidationStatus.CONFLICT and not reviewed_by_person(f)]
    stored = _stored_inputs(repo, ipo_id)
    conclusion = binding = None
    tests: list[ComplianceTest] = []
    if fields:
        ev = _policy(repo, ipo_id, None, "cap")
        conclusion, binding, tests = ev.result.conclusion, ev.result.binding_rule, ev.result.tests
    return ResultsOut(
        documents=[_doc_out(d) for d in sorted(docs, key=lambda d: d.created_at)], jobs=jobs,
        running=sum(1 for j in jobs if j.status in ("queued", "running")),
        needed=[NeededDoc(doc_type=t, label=label, required=req, have=t in have, how=how)
                for t, label, req, how in NEEDED_DOCS],
        counts={c.value: sum(1 for f in fields if f.confidence is c) for c in Confidence},
        open_items=len(opened),
        open_critical=sum(1 for f in opened if f.criticality is Criticality.CRITICAL),
        conflicts=len(conflicts), conflicts_suggested=sum(1 for f in conflicts if any(r.suggested for r in f.readings)),
        inputs_missing=[label for k, label in INPUTS_NEEDED.items() if getattr(stored, k) in (None, [])],
        conclusion=conclusion, binding_rule=binding, tests=tests,
        approval=current_approval(repo, ipo_id).label)


class FieldsOut(BaseModel):
    ipo_id: UUID
    counts: dict[str, int]
    fields: list[ExtractedField]


@app.get("/api/ipos/{ipo_id}/fields", response_model=FieldsOut)
def list_fields(ipo_id: UUID, repo: RepoDep, _user: UserDep, confidence: Confidence | None = None) -> FieldsOut:
    repo.get_ipo(ipo_id)
    fields = repo.latest_fields(ipo_id)
    counts = {c.value: sum(1 for f in fields if f.confidence is c) for c in Confidence}
    if confidence:
        fields = [f for f in fields if f.confidence is confidence]
    return FieldsOut(ipo_id=ipo_id, counts=counts, fields=fields)


@app.get("/api/ipos/{ipo_id}/fields/{field_name}/history", response_model=list[ExtractedField])
def field_history(ipo_id: UUID, field_name: str, repo: RepoDep, _user: UserDep,
                  period: str | None = None) -> list[ExtractedField]:
    repo.get_ipo(ipo_id)
    history = repo.field_history(ipo_id, field_name, period)
    if not history:
        raise HTTPException(status_code=404, detail="no such field for this IPO and period")
    return history


# --- Working and policy ------------------------------------------------------------------


PricePoint = Annotated[str, Field(pattern="^(cap|floor)$")]


class StatedCheckOut(BaseModel):
    name: str
    computed: Decimal | None
    stated: Decimal | None
    unit: str
    ok: bool | None
    stated_field_id: UUID | None
    note: str


class WorkingOut(BaseModel):
    ipo_id: UUID
    price_point: str
    price: Decimal | None
    annual_periods: list[str]
    metrics: list[CalculatedMetric]
    checks: list[StatedCheckOut]
    policy_facts: dict[str, Any]
    gaps: list[str]


def _working(repo: Repository, ipo_id: UUID, price_point: str) -> Working:
    repo.get_ipo(ipo_id)
    return build_working(ipo_id, repo.latest_fields(ipo_id), price_point)


@app.get("/api/ipos/{ipo_id}/anchor", response_model=AnchorAnalysis)
def get_anchor(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> AnchorAnalysis:
    """The anchor book from the allocation letter: rows, concentration, the letter's own split
    recomputed, and the NSE's post-anchor category split checked against the RHP."""
    repo.get_ipo(ipo_id)
    return analyse_anchor(ipo_id, repo.latest_fields(ipo_id))


@app.get("/api/ipos/{ipo_id}/anchor/record", response_model=TrackRecord)
def get_anchor_record(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> TrackRecord:
    """How past IPOs did after listing when the houses in this anchor book were in them. Descriptive only."""
    repo.get_ipo(ipo_id)
    fields = repo.latest_fields(ipo_id)
    return track_record(analyse_anchor(ipo_id, fields), as_of=opening_day(fields))


class BandPolicyLine(BaseModel):
    rule_id: str
    description: str
    floor: str
    cap: str
    floor_actual: str | None
    cap_actual: str | None


class PriceBandOut(PriceBand):
    policy: list[BandPolicyLine]  # each check at both ends of the band
    policy_differs: list[str]  # rules whose result depends on where in the band the issue prices


@app.get("/api/ipos/{ipo_id}/price-band", response_model=PriceBandOut)
def get_price_band(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> PriceBandOut:
    """Every price-dependent figure at the floor and the cap, and the policy checks at both ends.
    The decision is made at the cap; the floor view replaces the desk's manual conversion of
    figures published at the lower end of the band."""
    repo.get_ipo(ipo_id)
    band = build_band(ipo_id, repo.latest_fields(ipo_id))
    for row in band.rows:
        row.label, row.formula_text = METRICS.get(row.metric, (None, None))
    floor, cap = _policy(repo, ipo_id, None, "floor").result, _policy(repo, ipo_id, None, "cap").result
    floor_by = {t.rule_id: t for t in floor.tests}
    lines = [BandPolicyLine(rule_id=t.rule_id, description=t.description, floor=floor_by[t.rule_id].status.value,
                            cap=t.status.value, floor_actual=floor_by[t.rule_id].actual, cap_actual=t.actual)
             for t in cap.tests if t.rule_id in floor_by]
    return PriceBandOut(**band.model_dump(), policy=lines,
                        policy_differs=[x.rule_id for x in lines if x.floor != x.cap])


@app.get("/api/ipos/{ipo_id}/working", response_model=WorkingOut)
def get_working(ipo_id: UUID, repo: RepoDep, _user: UserDep, price_point: PricePoint = "cap") -> WorkingOut:
    """Metrics calculated in code from verified fields, and the document figures they reproduce."""
    w = _working(repo, ipo_id, price_point)
    return WorkingOut(ipo_id=w.ipo_id, price_point=w.price_point, price=w.price, annual_periods=w.annual_periods,
                      metrics=w.metrics, checks=[StatedCheckOut(**vars(c)) for c in w.checks],
                      policy_facts=vars(w.facts), gaps=w.gaps)


def _valuation(repo: Repository, ipo_id: UUID) -> Valuation:
    return analyse_valuation(ipo_id, repo.latest_fields(ipo_id),
                             expected_pat_next_fy_crore=_stored_inputs(repo, ipo_id).expected_pat_next_fy_crore)


@app.get("/api/ipos/{ipo_id}/valuation", response_model=Valuation)
def get_valuation(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> Valuation:
    """Multiples at both ends of the band, the RHP's peer table, CAGR and the printed figures recomputed."""
    repo.get_ipo(ipo_id)
    return _valuation(repo, ipo_id)


class AnalystInputs(BaseModel):
    """Facts that are not in the offer documents. Everything the documents state (market cap,
    PAT history, shares, price) comes from verified fields and cannot be typed in here."""

    model_config = ConfigDict(extra="forbid")

    rating: str | None = Field(default=None, max_length=40)
    rating_outlook: str | None = Field(default=None, max_length=40)
    free_float_pct: Decimal | None = Field(default=None, ge=0, le=100)
    bank_existing_shares: Decimal | None = Field(default=None, ge=0)  # from the exposure book
    proposed_allotment_crore: Decimal | None = Field(default=None, ge=0)
    group_existing_exposure_crore: Decimal | None = Field(default=None, ge=0)  # from the exposure book
    acquisition_price: Decimal | None = Field(default=None, gt=0)
    current_price: Decimal | None = Field(default=None, gt=0)
    # Application and its expected allotment. The multiples are scenarios, not forecasts.
    application_crore: Decimal | None = Field(default=None, gt=0)
    oversubscription_times: list[Annotated[Decimal, Field(gt=1, le=1000)]] | None = Field(default=None, max_length=8)
    limits_book: LimitsBook | None = None  # the bank's capital base and limits, as of a date
    # Cost of funds while the bid money is blocked: annual rate, and days from issue close to refund.
    cost_of_funds_pct: Decimal | None = Field(default=None, gt=0, le=30)
    days_blocked: Decimal | None = Field(default=None, gt=0, le=60)
    # The bank's Tier 1 capital and its capital-market exposures today, for the regulatory limits
    # in the policy file (a percentage of Tier 1). The bank's own figures: typed, never in the repo.
    tier1_capital_crore: Decimal | None = Field(default=None, gt=0)
    cme_aggregate_exposure_crore: Decimal | None = Field(default=None, ge=0)
    cme_direct_exposure_crore: Decimal | None = Field(default=None, ge=0)
    # IC note lines the documents do not state. The listing premium is an analyst's figure,
    # never computed or guessed; the RBI defaulter list is a check a person makes and records.
    sector_industry: str | None = Field(default=None, max_length=120)
    expected_listing_premium: Decimal | None = Field(default=None, ge=0)  # INR per share
    # The bank's forward price to book adds the year's expected profit to the book: an analyst figure.
    expected_pat_next_fy_crore: Decimal | None = Field(default=None, ge=-100_000, le=1_000_000)
    tentative_listing_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    rbi_defaulter_check: Literal["not on the list", "on the list"] | None = None
    rbi_defaulter_checked_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    # The committee note's recommendation and rationale: the analyst's own words. CapCheck and the
    # AI never draft, change or check it; the note prints it as an analyst input.
    analyst_rationale: str | None = Field(default=None, max_length=4000)


# Analyst inputs that feed the allotment plan and limits table, not the policy facts directly.
PLAN_INPUTS = {"application_crore", "oversubscription_times", "limits_book", "cost_of_funds_pct", "days_blocked",
               "tier1_capital_crore", "cme_aggregate_exposure_crore", "cme_direct_exposure_crore"}
# Analyst inputs that appear only in the IC note.
NOTE_INPUTS = {"sector_industry", "expected_listing_premium", "tentative_listing_date", "rbi_defaulter_check",
               "rbi_defaulter_checked_on", "expected_pat_next_fy_crore", "analyst_rationale"}


class PolicyResultOut(BaseModel):
    policy_version: str
    policy_confirmed_by: str | None = None  # the checker who confirmed this policy version, if any
    policy_confirmed_at: datetime | None = None
    price_point: str
    conclusion: str
    binding_rule: str | None
    monitoring: list[str] = []  # rules with nothing to test before listing, shown but not counted
    tests: list[ComplianceTest]
    gaps: list[str]
    max_allotment_crore: Decimal | None = None  # largest allotment every limit rule allows
    capacity_rule: str | None = None
    capacity_reason: str = ""
    facts: dict[str, Any] = {}
    allotment: AllotmentPlan | None = None
    allotment_source: str | None = None  # "typed" or "lowest oversubscription scenario"
    limits: list[LimitResult] = []


class InputsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: AnalystInputs
    reason: str | None = Field(default=None, max_length=1000)


class InputsOut(BaseModel):
    version: int
    values: AnalystInputs
    created_by: str | None
    created_at: datetime | None
    reason: str | None


def _stored_inputs(repo: Repository, ipo_id: UUID) -> AnalystInputs:
    rec = repo.latest_inputs(ipo_id)
    return AnalystInputs(**rec.values) if rec else AnalystInputs()


@app.get("/api/ipos/{ipo_id}/inputs", response_model=InputsOut)
def get_inputs(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> InputsOut:
    repo.get_ipo(ipo_id)
    rec = repo.latest_inputs(ipo_id)
    if rec is None:
        return InputsOut(version=0, values=AnalystInputs(), created_by=None, created_at=None, reason=None)
    return InputsOut(version=rec.version, values=AnalystInputs(**rec.values), created_by=rec.created_by,
                     created_at=rec.created_at, reason=rec.reason)


@app.put("/api/ipos/{ipo_id}/inputs", response_model=InputsOut)
def save_inputs(ipo_id: UUID, body: InputsIn, repo: RepoDep, audit: AuditDep, user: MakerDep) -> InputsOut:
    """Saves a new version of the analyst inputs; earlier versions are kept."""
    repo.get_ipo(ipo_id)
    before = repo.latest_inputs(ipo_id)
    values = body.values.model_dump(mode="json", exclude_none=True)
    rec = repo.add_inputs(AnalystInputsRecord(ipo_id=ipo_id, values=values, created_by=user.name,
                                              reason=(body.reason or "").strip() or None))
    audit.record(actor=user.name, role=user.role.value, action="inputs_saved", entity="ipo", entity_id=str(ipo_id),
                 before=before.values if before else None, after=rec.values, reason=rec.reason, version=rec.version)
    return InputsOut(version=rec.version, values=body.values, created_by=rec.created_by, created_at=rec.created_at,
                     reason=rec.reason)


@dataclass(frozen=True)
class _Evaluation:
    working: Working
    facts: PolicyFacts
    policy: Policy
    result: PolicyResult
    allotment: AllotmentPlan
    allotment_source: str | None
    limits: list[LimitResult]


def _current_policy(repo: Repository) -> Policy:
    """The packaged policy rules, confirmed if a checker has confirmed this version."""
    policy = load_policy()
    rec = repo.policy_confirmation(policy.version)
    return confirm(policy, rec.confirmed_by, rec.created_at) if rec else policy


def _policy(repo: Repository, ipo_id: UUID, inputs: AnalystInputs | None, price_point: str) -> _Evaluation:
    """Policy on verified document facts plus analyst inputs: the saved ones, or a what-if set.

    When no allotment is typed but an application is, the policy limits are tested on the
    largest expected allotment (the lowest oversubscription scenario)."""
    w = _working(repo, ipo_id, price_point)
    ipo = repo.get_ipo(ipo_id)
    inputs = inputs if inputs is not None else _stored_inputs(repo, ipo_id)
    policy = _current_policy(repo)
    plan = plan_allotment(ipo_id, w, policy.rules, application_crore=inputs.application_crore,
                          times=inputs.oversubscription_times, existing_shares=inputs.bank_existing_shares,
                          bank_capital_and_reserves_crore=(inputs.limits_book.capital_and_reserves_crore
                                                           if inputs.limits_book else None),
                          days_blocked=inputs.days_blocked, cost_of_funds_pct=inputs.cost_of_funds_pct,
                          subscription=subscription_status(repo.latest_fields(ipo_id)))
    values = inputs.model_dump(exclude=PLAN_INPUTS | NOTE_INPUTS)
    source = "typed" if values.get("proposed_allotment_crore") is not None else None
    if source is None and plan.largest_expected_allotment_crore is not None:
        values["proposed_allotment_crore"] = plan.largest_expected_allotment_crore
        actual = plan.actual is not None and plan.actual.value_crore == plan.largest_expected_allotment_crore
        source = ("actual QIB subscription (NSE bid details)" if actual else "lowest oversubscription scenario")
    facts = replace(w.facts, **values)
    exposures = {lim["exposure_input"]: getattr(inputs, lim["exposure_input"], None)
                 for lim in policy.limits if lim.get("exposure_input")}
    limits = (evaluate_limits(inputs.limits_book, inputs.application_crore, ipo.board)
              + cme_limits(policy, inputs.tier1_capital_crore, exposures, inputs.application_crore))
    return _Evaluation(w, facts, policy, evaluate(ipo_id, facts, policy), plan, source, limits)


@app.post("/api/ipos/{ipo_id}/policy/evaluate", response_model=PolicyResultOut)
def evaluate_policy(ipo_id: UUID, repo: RepoDep, audit: AuditDep, user: PreparerOrCheckerDep,
                    inputs: Annotated[AnalystInputs | None, Body()] = None,
                    price_point: PricePoint = "cap") -> PolicyResultOut:
    """With no body, uses the saved analyst inputs. A body is a what-if: evaluated, not saved."""
    ev = _policy(repo, ipo_id, inputs, price_point)
    w, facts, policy, result = ev.working, ev.facts, ev.policy, ev.result
    cap = capacity(ipo_id, facts, policy)
    used = inputs if inputs is not None else _stored_inputs(repo, ipo_id)
    audit.record(actor=user.name, role=user.role.value, action="policy_evaluated", entity="ipo", entity_id=str(ipo_id),
                 after={"conclusion": result.conclusion, "price_point": price_point, "what_if": inputs is not None,
                        "analyst_inputs": used.model_dump(mode="json", exclude_none=True)}, version=1)
    return PolicyResultOut(policy_version=policy.version, policy_confirmed_by=policy.confirmed_by,
                           policy_confirmed_at=policy.confirmed_at, price_point=price_point,
                           conclusion=result.conclusion, binding_rule=result.binding_rule,
                           monitoring=list(result.monitoring), tests=result.tests, gaps=w.gaps,
                           max_allotment_crore=cap.max_allotment_crore, capacity_rule=cap.binding_rule,
                           capacity_reason=cap.reason, facts=vars(facts), allotment=ev.allotment,
                           allotment_source=ev.allotment_source, limits=ev.limits)


# --- The policy itself: its version, and a checker's confirmation of it -------------------


class PolicyOut(BaseModel):
    version: str
    source: str
    confirmed_by: str | None
    confirmed_at: datetime | None
    rules: list[dict[str, Any]]  # id, description, clause (section and page only, never the policy's text)
    limits: list[dict[str, Any]]


def _policy_out(policy: Policy) -> PolicyOut:
    rules = [{"id": r["id"], "description": r["description"], "clause": r.get("clause")} for r in policy.rules]
    limits = [{"id": x["id"], "description": x["description"], "max_pct_of_tier1": x["max_pct_of_tier1"],
               "source": x["source"], "status": x.get("status")} for x in policy.limits]
    return PolicyOut(version=policy.version, source=policy.source, confirmed_by=policy.confirmed_by,
                     confirmed_at=policy.confirmed_at, rules=rules, limits=limits)


@app.get("/api/policy", response_model=PolicyOut)
def get_policy(repo: RepoDep, _user: UserDep) -> PolicyOut:
    return _policy_out(_current_policy(repo))


class ConfirmPolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_version: str = Field(min_length=1, max_length=40)
    reason: str | None = Field(default=None, max_length=1000)


@app.post("/api/policy/confirm", response_model=PolicyOut, status_code=201)
def confirm_policy(body: ConfirmPolicyIn, repo: RepoDep, audit: AuditDep, user: CheckerDep) -> PolicyOut:
    """A checker confirms that the packaged rules match the bank's policy. Until then every
    conclusion is blocked. Recorded once per version, in the repository and the audit log; the
    rules file is never edited at run time."""
    policy = load_policy()
    if body.policy_version != policy.version:
        raise HTTPException(409, f"the policy in use is {policy.version}, not {body.policy_version}; reload the page")
    rec = PolicyConfirmationRecord(policy_version=policy.version, confirmed_by=user.name,
                                   reason=(body.reason or "").strip() or None)
    try:
        rec = repo.add_policy_confirmation(rec)
    except AlreadyDecided as exc:
        raise HTTPException(409, str(exc)) from exc
    audit.record(actor=user.name, role=user.role.value, action="policy_confirmed", entity="policy",
                 entity_id=policy.version, after={"policy_version": policy.version, "confirmed_by": user.name,
                                                  "rules": [r["id"] for r in policy.rules],
                                                  "limits": [x["id"] for x in policy.limits]},
                 reason=rec.reason, version=1)
    return _policy_out(confirm(policy, rec.confirmed_by, rec.created_at))


# --- Exports -------------------------------------------------------------------------------

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@app.post("/api/ipos/{ipo_id}/exports/working.xlsx", response_class=Response,
          responses={200: {"content": {XLSX: {}}}})
def export_working(ipo_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep,
                   user: PreparerOrCheckerDep, price_point: PricePoint = "cap") -> Response:
    """Excel IPO Working with live formulas, exception report and conflict register, on the saved
    analyst inputs. The cover states the approval status. A copy is kept in object storage and
    its SHA-256 goes into the audit log, so any copy can be checked."""
    ipo = repo.get_ipo(ipo_id)
    ev = _policy(repo, ipo_id, None, price_point)
    w, facts, policy, result = ev.working, ev.facts, ev.policy, ev.result
    approval = current_approval(repo, ipo_id)
    now = datetime.now(UTC)
    data = build_ipo_working_xlsx(ipo=ipo, documents=repo.list_documents(ipo_id), fields=repo.latest_fields(ipo_id),
                                  working=w, policy=policy, result=result, facts=facts, generated_by=user.name,
                                  generated_at=now, approval=approval.label, allotment=ev.allotment,
                                  limits=ev.limits, limits_book=_stored_inputs(repo, ipo_id).limits_book,
                                  oversubscription_times=_stored_inputs(repo, ipo_id).oversubscription_times,
                                  anchor=analyse_anchor(ipo_id, repo.latest_fields(ipo_id)),
                                  band=build_band(ipo_id, repo.latest_fields(ipo_id)),
                                  valuation=_valuation(repo, ipo_id))
    digest = hashlib.sha256(data).hexdigest()
    key = f"exports/{ipo_id}/{now:%Y%m%dT%H%M%SZ}-{digest[:12]}-working.xlsx"
    store.put(key, data)
    audit.record(actor=user.name, role=user.role.value, action="working_exported", entity="ipo", entity_id=str(ipo_id),
                 after={"sha256": digest, "key": key, "price_point": price_point,
                        "policy_conclusion": result.conclusion, "approval": approval.state,
                        "snapshot_sha256": approval.current_sha256}, version=1)
    name = re.sub(r"[^A-Za-z0-9]+", "_", ipo.issuer_name).strip("_")[:60] or "IPO"
    return Response(content=data, media_type=XLSX, headers={
        "Content-Disposition": f'attachment; filename="{name}_IPO_Working_{now:%Y%m%d}.xlsx"',
        "X-Content-SHA256": digest, "X-CapCheck-Approval": approval.state})


# --- IC note -------------------------------------------------------------------------------

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _note(repo: Repository, ipo_id: UUID, user_name: str,
          build: Callable[..., ICNote] | None = None) -> ICNote:
    """The evidence file by default; build_committee_note makes the short note from the same data."""
    ipo = repo.get_ipo(ipo_id)
    ev = _policy(repo, ipo_id, None, "cap")
    w, facts, policy, result = ev.working, ev.facts, ev.policy, ev.result
    rec = repo.latest_inputs(ipo_id)
    return (build or build_note)(
        ipo_id=ipo_id, issuer=ipo.issuer_name, fields=repo.latest_fields(ipo_id), working=w, policy_result=result,
        policy=policy, capacity=capacity(ipo_id, facts, policy),
        inputs=rec.values if rec else {}, inputs_by=rec.created_by if rec else None,
        inputs_version=rec.version if rec else 0, documents=repo.list_documents(ipo_id),
        approval=current_approval(repo, ipo_id), generated_by=user_name, generated_at=datetime.now(UTC),
        allotment=ev.allotment, limits=ev.limits, anchor=analyse_anchor(ipo_id, repo.latest_fields(ipo_id)),
        band=build_band(ipo_id, repo.latest_fields(ipo_id)),
        valuation=_valuation(repo, ipo_id))


def _keep_note(store: StoreDep, audit: AuditDep, user: UserDep, note: ICNote, data: bytes, kind: str,
               action: str) -> Response:
    """Stored, and its SHA-256 in the audit log, like the Excel working."""
    digest = hashlib.sha256(data).hexdigest()
    now = note.generated_at
    key = f"exports/{note.ipo_id}/{now:%Y%m%dT%H%M%SZ}-{digest[:12]}-{kind.lower().replace('_', '-')}.docx"
    store.put(key, data)
    audit.record(actor=user.name, role=user.role.value, action=action, entity="ipo", entity_id=str(note.ipo_id),
                 after={"sha256": digest, "key": key, "approval": note.approval_state,
                        "snapshot_sha256": note.snapshot_sha256, "facts": note.stats.facts,
                        "calcs": note.stats.calcs, "inputs": note.stats.inputs}, version=1)
    name = re.sub(r"[^A-Za-z0-9]+", "_", note.issuer).strip("_")[:60] or "IPO"
    return Response(content=data, media_type=DOCX, headers={
        "Content-Disposition": f'attachment; filename="{name}_{kind}_{now:%Y%m%d}.docx"',
        "X-Content-SHA256": digest, "X-CapCheck-Approval": note.approval_state})


@app.get("/api/ipos/{ipo_id}/note/committee", response_model=ICNote)
def get_committee_note(ipo_id: UUID, repo: RepoDep, user: UserDep) -> ICNote:
    """The short note the committee reads. Its numbers carry the same references as the evidence file."""
    return _note(repo, ipo_id, user.name, build_committee_note)


@app.post("/api/ipos/{ipo_id}/exports/committee-note.docx", response_class=Response,
          responses={200: {"content": {DOCX: {}}}})
def export_committee_note(ipo_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep,
                          user: PreparerOrCheckerDep) -> Response:
    """The short note in Word: no tags, sources, names or times. Those are in the evidence file."""
    note = _note(repo, ipo_id, user.name, build_committee_note)
    return _keep_note(store, audit, user, note, build_committee_docx(note), "Committee_Note",
                      "committee_note_exported")


@app.get("/api/ipos/{ipo_id}/note", response_model=ICNote)
def get_note(ipo_id: UUID, repo: RepoDep, user: UserDep) -> ICNote:
    """The evidence file: fixed wording around numbers that each resolve to a fact, a calculation or an input."""
    return _note(repo, ipo_id, user.name)


@app.post("/api/ipos/{ipo_id}/exports/note.docx", response_class=Response,
          responses={200: {"content": {DOCX: {}}}})
def export_note(ipo_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: PreparerOrCheckerDep) -> Response:
    """Word copy of the evidence file: tagged numbers, source appendices and the approval record."""
    note = _note(repo, ipo_id, user.name)
    return _keep_note(store, audit, user, note, build_note_docx(note), "Evidence_File", "note_exported")


# --- Audit ---------------------------------------------------------------------------------


@app.get("/api/ipos/{ipo_id}/audit", response_model=list[AuditEvent])
def ipo_audit(ipo_id: UUID, repo: RepoDep, audit: AuditDep, _user: UserDep,
              limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[AuditEvent]:
    """Audit trail for one IPO and its documents, newest first."""
    repo.get_ipo(ipo_id)
    ids = {str(ipo_id), *(str(d.id) for d in repo.list_documents(ipo_id))}
    events = [e for e in audit.store.all() if e.entity_id in ids]
    return events[::-1][:limit]


@app.get("/api/audit", response_model=list[AuditEvent])
def all_audit(audit: AuditDep, _user: AdminDep, limit: Annotated[int, Query(ge=1, le=1000)] = 200,
              action: str | None = None) -> list[AuditEvent]:
    """Whole audit log, newest first (sign-ins included). Admins only."""
    events = [e for e in audit.store.all() if action is None or e.action == action]
    return events[::-1][:limit]


@app.get("/api/audit/verify")
def audit_verify(audit: AuditDep, checkpoints: CheckpointsDep, _user: UserDep) -> dict:
    """The hash chain, and the log against the latest signed checkpoint: the chain alone cannot
    show that the newest events were not deleted or the whole chain rebuilt."""
    result = verify_chain(audit.store.all())
    out: dict[str, Any] = {"ok": result.ok, "checked": result.checked, "first_bad_seq": result.first_bad_seq,
                           "reason": result.reason, "checkpoint": None}
    if checkpoints is None:
        out["checkpoint"] = {"configured": False, "reason": "no signing key configured; only the chain is checked"}
        return out
    latest, against = checkpoints.verify(audit)
    if latest is None or against is None:
        out["checkpoint"] = {"configured": True, "count": 0, "ephemeral": checkpoints.ephemeral,
                             "reason": "no checkpoint signed yet; one is signed after each checker decision"}
        return out
    out["ok"] = result.ok and against.ok
    out["checkpoint"] = {"configured": True, "count": checkpoints.sink.count(), "ephemeral": checkpoints.ephemeral,
                         "seq": latest.seq, "head_hash": latest.head_hash, "issued_at": latest.issued_at,
                         "ok": against.ok, "reason": against.reason}
    return out


@app.post("/api/audit/checkpoints", status_code=201)
def audit_checkpoint(audit: AuditDep, checkpoints: CheckpointsDep, user: AdminDep) -> dict:
    """Sign the log's head now (admins). Also done after each checker decision."""
    if checkpoints is None:
        raise HTTPException(status_code=409, detail="no audit signing key is configured")
    cp = checkpoints.issue(audit)
    if cp is None:
        raise HTTPException(status_code=409, detail="the audit log is empty")
    audit.record(actor=user.name, role=user.role.value, action="audit_checkpoint_signed", entity="audit",
                 after={"seq": cp.seq, "head_hash": cp.head_hash})
    return {**cp.to_dict(), "public_key_pem": checkpoints.public_key_pem()}
