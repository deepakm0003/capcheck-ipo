"""FastAPI application. Early skeleton: health, AI kill switch status, policy evaluation and
audit verification. Document, extraction and review routes are added as the pipeline lands."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict

from capcheck import __version__
from capcheck.audit.chain import AuditLog, InMemoryAuditStore, verify_chain
from capcheck.config import get_settings
from capcheck.domain.records import ComplianceTest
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
