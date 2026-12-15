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
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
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
from capcheck.domain.records import AuditEvent, CalculatedMetric, ComplianceTest, Confidence, ExtractedField
from capcheck.engine.allotment import AllotmentPlan, LimitResult, LimitsBook, evaluate_limits, plan_allotment
from capcheck.engine.anchor import AnchorAnalysis, analyse_anchor
from capcheck.engine.band import PriceBand, build_band
from capcheck.engine.valuation import Valuation, analyse_valuation
from capcheck.engine.working import Working, build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.extract.candidates import SPEC_FILES
from capcheck.ingest.storage import document_keys
from capcheck.ingest.validate import UploadRejected, check_pdf
from capcheck.note.builder import build_note
from capcheck.note.docx_export import build_note_docx
from capcheck.note.model import ICNote
from capcheck.note.names import METRICS
from capcheck.pipeline.jobs import dispatch
from capcheck.policy.engine import Policy, PolicyFacts, PolicyResult, capacity, evaluate, load_policy
from capcheck.services import get_audit_log, get_repo, get_scanner, get_store  # noqa: F401  (tests override these)
from capcheck.store.repo import (
    AnalystInputsRecord,
    DocumentRecord,
    DuplicateDocument,
    IPORecord,
    JobRecord,
    NotFound,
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

login_throttle = LoginThrottle()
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
            "max_tokens_per_ipo": s.llm_max_tokens_per_ipo,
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
def login(body: LoginIn, response: Response, users: UsersDep, audit: AuditDep) -> MeOut:
    name = body.username.strip().lower()
    actor = name if NAME_RE.match(name) else "unknown"
    if login_throttle.locked(name):
        audit.record(actor=actor, role="none", action="login_locked", entity="user", entity_id=actor)
        raise HTTPException(status_code=429, detail="too many failed sign-ins; try again in 15 minutes")
    user = users.authenticate(name, body.password)
    if user is None:
        login_throttle.failed(name)
        audit.record(actor=actor, role="none", action="login_failed", entity="user", entity_id=actor)
        raise HTTPException(status_code=401, detail="wrong user name or password")
    login_throttle.succeeded(name)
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
    repo: RepoDep, store: StoreDep, audit: AuditDep, scanner: ScannerDep, user: MakerDep,
) -> DocumentOut:
    repo.get_ipo(ipo_id)
    s = get_settings()
    max_bytes = s.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never read more than the limit allows
    try:
        checked = check_pdf(data, max_bytes=max_bytes, max_pages=s.max_pdf_pages, scanner=scanner)
    except UploadRejected as exc:
        audit.record(actor=user.name, role=user.role.value, action="upload_rejected", entity="ipo",
                     entity_id=str(ipo_id), after={"reason": str(exc), "file_name": _safe_name(file.filename)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    original_key, sanitised_key = document_keys(checked.sha256)
    doc = DocumentRecord(ipo_id=ipo_id, file_name=_safe_name(file.filename), doc_type=doc_type.value,
                         confidentiality=confidentiality.value, sha256=checked.sha256, size_bytes=checked.size_bytes,
                         page_count=checked.page_count, original_key=original_key, sanitised_key=sanitised_key,
                         uploaded_by=user.name)
    store.put(original_key, data)
    store.put(sanitised_key, checked.sanitised_pdf)
    try:
        repo.add_document(doc)
    except DuplicateDocument as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    out = _doc_out(doc, active_content_removed=list(checked.active_content), warnings=list(checked.warnings))
    audit.record(actor=user.name, role=user.role.value, action="document_uploaded", entity="document",
                 entity_id=str(doc.id), after=out.model_dump(mode="json"))
    return out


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


@app.get("/api/ipos/{ipo_id}/valuation", response_model=Valuation)
def get_valuation(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> Valuation:
    """Multiples at both ends of the band, the RHP's peer table, CAGR and the printed figures recomputed."""
    repo.get_ipo(ipo_id)
    return analyse_valuation(ipo_id, repo.latest_fields(ipo_id))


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
    # IC note lines the documents do not state. The listing premium is an analyst's figure,
    # never computed or guessed; the RBI defaulter list is a check a person makes and records.
    sector_industry: str | None = Field(default=None, max_length=120)
    expected_listing_premium: Decimal | None = Field(default=None, ge=0)  # INR per share
    tentative_listing_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    rbi_defaulter_check: Literal["not on the list", "on the list"] | None = None
    rbi_defaulter_checked_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


# Analyst inputs that feed the allotment plan and limits table, not the policy facts directly.
PLAN_INPUTS = {"application_crore", "oversubscription_times", "limits_book", "cost_of_funds_pct", "days_blocked"}
# Analyst inputs that appear only in the IC note.
NOTE_INPUTS = {"sector_industry", "expected_listing_premium", "tentative_listing_date", "rbi_defaulter_check",
               "rbi_defaulter_checked_on"}


class PolicyResultOut(BaseModel):
    policy_version: str
    price_point: str
    conclusion: str
    binding_rule: str | None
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


def _policy(repo: Repository, ipo_id: UUID, inputs: AnalystInputs | None, price_point: str) -> _Evaluation:
    """Policy on verified document facts plus analyst inputs: the saved ones, or a what-if set.

    When no allotment is typed but an application is, the policy limits are tested on the
    largest expected allotment (the lowest oversubscription scenario)."""
    w = _working(repo, ipo_id, price_point)
    ipo = repo.get_ipo(ipo_id)
    inputs = inputs if inputs is not None else _stored_inputs(repo, ipo_id)
    policy = load_policy()
    plan = plan_allotment(ipo_id, w, policy.rules, application_crore=inputs.application_crore,
                          times=inputs.oversubscription_times, existing_shares=inputs.bank_existing_shares,
                          bank_capital_and_reserves_crore=(inputs.limits_book.capital_and_reserves_crore
                                                           if inputs.limits_book else None),
                          days_blocked=inputs.days_blocked, cost_of_funds_pct=inputs.cost_of_funds_pct)
    values = inputs.model_dump(exclude=PLAN_INPUTS | NOTE_INPUTS)
    source = "typed" if values.get("proposed_allotment_crore") is not None else None
    if source is None and plan.largest_expected_allotment_crore is not None:
        values["proposed_allotment_crore"] = plan.largest_expected_allotment_crore
        source = "lowest oversubscription scenario"
    facts = replace(w.facts, **values)
    limits = evaluate_limits(inputs.limits_book, inputs.application_crore, ipo.board)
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
    return PolicyResultOut(policy_version=policy.version, price_point=price_point, conclusion=result.conclusion,
                           binding_rule=result.binding_rule, tests=result.tests, gaps=w.gaps,
                           max_allotment_crore=cap.max_allotment_crore, capacity_rule=cap.binding_rule,
                           capacity_reason=cap.reason, facts=vars(facts), allotment=ev.allotment,
                           allotment_source=ev.allotment_source, limits=ev.limits)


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
                                  valuation=analyse_valuation(ipo_id, repo.latest_fields(ipo_id)))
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


def _note(repo: Repository, ipo_id: UUID, user_name: str) -> ICNote:
    ipo = repo.get_ipo(ipo_id)
    ev = _policy(repo, ipo_id, None, "cap")
    w, facts, policy, result = ev.working, ev.facts, ev.policy, ev.result
    rec = repo.latest_inputs(ipo_id)
    return build_note(
        ipo_id=ipo_id, issuer=ipo.issuer_name, fields=repo.latest_fields(ipo_id), working=w, policy_result=result,
        policy=policy, capacity=capacity(ipo_id, facts, policy),
        inputs=rec.values if rec else {}, inputs_by=rec.created_by if rec else None,
        inputs_version=rec.version if rec else 0, documents=repo.list_documents(ipo_id),
        approval=current_approval(repo, ipo_id), generated_by=user_name, generated_at=datetime.now(UTC),
        allotment=ev.allotment, limits=ev.limits, anchor=analyse_anchor(ipo_id, repo.latest_fields(ipo_id)),
        band=build_band(ipo_id, repo.latest_fields(ipo_id)),
        valuation=analyse_valuation(ipo_id, repo.latest_fields(ipo_id)))


@app.get("/api/ipos/{ipo_id}/note", response_model=ICNote)
def get_note(ipo_id: UUID, repo: RepoDep, user: UserDep) -> ICNote:
    """The IC note: fixed wording around numbers that each resolve to a fact, a calculation or an input."""
    return _note(repo, ipo_id, user.name)


@app.post("/api/ipos/{ipo_id}/exports/note.docx", response_class=Response,
          responses={200: {"content": {DOCX: {}}}})
def export_note(ipo_id: UUID, repo: RepoDep, store: StoreDep, audit: AuditDep, user: PreparerOrCheckerDep) -> Response:
    """Word copy of the IC note with tagged numbers and source appendices. Kept in object storage
    and its SHA-256 recorded in the audit log, like the Excel working."""
    note = _note(repo, ipo_id, user.name)
    data = build_note_docx(note)
    digest = hashlib.sha256(data).hexdigest()
    now = note.generated_at
    key = f"exports/{ipo_id}/{now:%Y%m%dT%H%M%SZ}-{digest[:12]}-ic-note.docx"
    store.put(key, data)
    audit.record(actor=user.name, role=user.role.value, action="note_exported", entity="ipo", entity_id=str(ipo_id),
                 after={"sha256": digest, "key": key, "approval": note.approval_state,
                        "snapshot_sha256": note.snapshot_sha256, "facts": note.stats.facts,
                        "calcs": note.stats.calcs, "inputs": note.stats.inputs}, version=1)
    name = re.sub(r"[^A-Za-z0-9]+", "_", note.issuer).strip("_")[:60] or "IPO"
    return Response(content=data, media_type=DOCX, headers={
        "Content-Disposition": f'attachment; filename="{name}_IC_Note_{now:%Y%m%d}.docx"',
        "X-Content-SHA256": digest, "X-CapCheck-Approval": note.approval_state})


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
def audit_verify(audit: AuditDep, _user: UserDep) -> dict:
    result = verify_chain(audit.store.all())
    return {"ok": result.ok, "checked": result.checked, "first_bad_seq": result.first_bad_seq,
            "reason": result.reason}
