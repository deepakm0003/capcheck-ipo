"""FastAPI application. Early skeleton: health, AI kill switch status, policy evaluation and
audit verification. Document, extraction and review routes are added as the pipeline lands."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict

from capcheck import __version__
from capcheck.audit.chain import AuditLog, InMemoryAuditStore, verify_chain
from capcheck.config import get_settings
from capcheck.domain.records import ComplianceTest
from capcheck.ingest.scan import ClamdScanner, NoScanner, VirusScanner
from capcheck.ingest.storage import LocalStore, ObjectStore, S3Store, document_keys
from capcheck.ingest.validate import UploadRejected, check_pdf
from capcheck.policy.engine import PolicyFacts, evaluate, load_policy

app = FastAPI(
    title="CapCheck IPO",
    version=__version__,
    description="Evidence-grounded decision support for IPO notes. AI reads, code calculates, a person decides.",
)

# Replaced by the PostgreSQL store once the database layer lands.
audit_log = AuditLog(InMemoryAuditStore())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/ai-mode")
def ai_mode() -> dict[str, str]:
    """Current AI kill-switch position: remote, local_only or deterministic_only."""
    return {"ai_mode": get_settings().ai_mode.value}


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
def evaluate_policy(ipo_id: UUID, facts: PolicyFactsIn) -> PolicyResultOut:
    policy = load_policy()
    result = evaluate(ipo_id, PolicyFacts(**facts.model_dump()), policy)
    audit_log.record(actor="system", role="engine", action="policy_evaluated", entity="ipo",
                     entity_id=str(ipo_id), after={"conclusion": result.conclusion}, version=1)
    return PolicyResultOut(policy_version=policy.version, conclusion=result.conclusion,
                           binding_rule=result.binding_rule, tests=result.tests)


@app.get("/api/audit/verify")
def audit_verify() -> dict:
    result = verify_chain(audit_log.store.all())
    return {"ok": result.ok, "checked": result.checked, "first_bad_seq": result.first_bad_seq,
            "reason": result.reason}


# --- Document upload (Task 1: file registry) -----------------------------------------


class DocType(StrEnum):
    RHP = "rhp"
    DRHP = "drhp"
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
    ipo_id: UUID
    file_name: str
    doc_type: DocType
    confidentiality: Confidentiality
    sha256: str
    size_bytes: int
    page_count: int
    active_content_removed: list[str]
    warnings: list[str]


@lru_cache
def get_store() -> ObjectStore:
    s = get_settings()
    if s.storage_backend == "s3":
        return S3Store(s.s3_bucket, s.s3_endpoint_url,
                       s.s3_access_key.get_secret_value() if s.s3_access_key else None,
                       s.s3_secret_key.get_secret_value() if s.s3_secret_key else None, s.s3_kms_key_id)
    return LocalStore(s.local_storage_dir)


def get_scanner() -> VirusScanner:
    s = get_settings()
    return ClamdScanner(s.clamd_host, s.clamd_port) if s.clamd_host else NoScanner()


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
) -> DocumentOut:
    s = get_settings()
    max_bytes = s.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never read more than the limit allows
    try:
        checked = check_pdf(data, max_bytes=max_bytes, max_pages=s.max_pdf_pages, scanner=get_scanner())
    except UploadRejected as exc:
        audit_log.record(actor="analyst", role="analyst", action="upload_rejected", entity="document",
                         entity_id=str(ipo_id), after={"reason": str(exc)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    original_key, sanitised_key = document_keys(checked.sha256)
    store = get_store()
    store.put(original_key, data)
    store.put(sanitised_key, checked.sanitised_pdf)

    out = DocumentOut(ipo_id=ipo_id, file_name=_safe_name(file.filename), doc_type=doc_type,
                      confidentiality=confidentiality, sha256=checked.sha256, size_bytes=checked.size_bytes,
                      page_count=checked.page_count, active_content_removed=list(checked.active_content),
                      warnings=list(checked.warnings))
    audit_log.record(actor="analyst", role="analyst", action="document_uploaded", entity="document",
                     entity_id=checked.sha256, after=out.model_dump(mode="json"))
    return out
