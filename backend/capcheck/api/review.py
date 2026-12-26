"""Maker-checker routes: field review, submission for approval, the checker's decision, and
the approval status that outputs print. The rules themselves are in capcheck.review."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from capcheck.api.deps import AuditDep, CheckerDep, CheckpointsDep, MakerDep, RepoDep, UserDep
from capcheck.domain.records import Criticality, ExtractedField
from capcheck.policy.engine import load_policy
from capcheck.review import (
    MAX_BATCH,
    MAX_TEXT,
    ApprovalState,
    ReviewError,
    approval_state,
    decide,
    make_submission,
    open_critical,
    review_batch,
    review_field,
)
from capcheck.store.repo import AlreadyDecided, DecisionRecord, Repository, SubmissionRecord

router = APIRouter(prefix="/api", tags=["review"])


def _fail(exc: ReviewError) -> HTTPException:
    detail: str | dict = str(exc)
    if exc.details:
        detail = {"message": str(exc), "open_items": exc.details}
    return HTTPException(status_code=exc.status, detail=detail)


def current_approval(repo: Repository, ipo_id: UUID) -> ApprovalState:
    sub = repo.latest_submission(ipo_id)
    return approval_state(repo.latest_fields(ipo_id), repo.latest_inputs(ipo_id), load_policy().version, sub,
                          repo.decision_for(sub.id) if sub else None)


# --- field review (maker) ----------------------------------------------------------------


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str | None = Field(default=None, max_length=40)
    expected_version: int = Field(ge=1)
    action: Literal["accept", "correct", "resolve"]
    # A number for a numeric field; the text or the ISO date for a text or date field. The
    # review rules check the kind against the field's unit.
    value: Decimal | Annotated[str, Field(max_length=MAX_TEXT)] | None = None
    reading: int | None = Field(default=None, ge=0, le=20)  # for "resolve": which source's reading
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/ipos/{ipo_id}/fields/{field_name}/review", response_model=ExtractedField)
def review(ipo_id: UUID, field_name: str, body: ReviewIn, repo: RepoDep, audit: AuditDep,
           user: MakerDep) -> ExtractedField:
    """Accept a value as stated in the document, correct it with a reason, or resolve a conflict
    by choosing one source's reading with a reason. Adds a version; the earlier ones stay.
    expected_version stops two people overwriting each other."""
    repo.get_ipo(ipo_id)
    history = repo.field_history(ipo_id, field_name, body.period)
    if not history:
        raise HTTPException(status_code=404, detail="no such field for this IPO and period")
    latest = history[-1]
    try:
        new = review_field(latest, user=user.name, action=body.action, expected_version=body.expected_version,
                           value=body.value, reason=body.reason, reading=body.reading)
    except ReviewError as exc:
        raise _fail(exc) from exc
    [saved] = repo.add_fields([new], reason=new.reason or "reviewed")
    audit.record(actor=user.name, role=user.role.value, action="field_reviewed", entity="ipo", entity_id=str(ipo_id),
                 before={"field": latest.field, "period": latest.period, "version": latest.version,
                         "value": latest.value, "confidence": latest.confidence.value},
                 after={"field": saved.field, "period": saved.period, "version": saved.version, "value": saved.value,
                        "action": body.action, "status": saved.status.value},
                 reason=saved.reason, version=saved.version)
    return saved


class BatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(max_length=120)
    period: str | None = Field(default=None, max_length=40)
    expected_version: int = Field(ge=1)


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[BatchItem] = Field(min_length=1, max_length=MAX_BATCH)


@router.post("/ipos/{ipo_id}/fields-review", response_model=list[ExtractedField])
def review_page(ipo_id: UUID, body: BatchIn, repo: RepoDep, audit: AuditDep, user: MakerDep) -> list[ExtractedField]:
    """Confirm the values printed on one page together, after comparing them with that page; or
    confirm together that the document does not print the values the reader did not find.
    Every value gets its own version and its own audit entry, as if confirmed one by one."""
    repo.get_ipo(ipo_id)
    now = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    keys = [(i.field, i.period) for i in body.items]
    if len(set(keys)) != len(keys):
        raise HTTPException(status_code=422, detail="the same value is listed twice")
    if any(k not in now for k in keys):
        raise HTTPException(status_code=404, detail="no such field for this IPO and period")
    before = [now[k] for k in keys]
    try:
        new = review_batch(before, user=user.name, versions=[i.expected_version for i in body.items])
    except ReviewError as exc:
        raise _fail(exc) from exc
    saved = repo.add_fields(new, reason=new[0].reason or "reviewed")
    for old, s in zip(before, saved, strict=True):
        audit.record(actor=user.name, role=user.role.value, action="field_reviewed", entity="ipo",
                     entity_id=str(ipo_id),
                     before={"field": old.field, "period": old.period, "version": old.version, "value": old.value,
                             "confidence": old.confidence.value},
                     after={"field": s.field, "period": s.period, "version": s.version, "value": s.value,
                            "action": "accept" if s.value is not None else "not_in_document",
                            "status": s.status.value, "together": len(saved)},
                     reason=s.reason, version=s.version)
    return saved


# --- submission (maker) and decision (checker) ---------------------------------------------


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=2000)
    with_open_items: bool = False  # send critical values nobody has settled; `note` then gives the reason


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "return"]
    reason: str | None = Field(default=None, max_length=2000)


class SubmissionOut(BaseModel):
    id: UUID
    ipo_id: UUID
    submitted_by: str
    snapshot_sha256: str
    preparers: list[str]
    note: str | None
    field_count: int
    created_at: datetime


class DecisionOut(BaseModel):
    id: UUID
    submission_id: UUID
    checker: str
    decision: str
    reason: str | None
    created_at: datetime


class OpenItem(BaseModel):
    field: str
    period: str | None
    confidence: str
    critical: bool
    why: list[str]


class ApprovalOut(BaseModel):
    state: str
    label: str
    current_sha256: str
    submission: SubmissionOut | None
    decision: DecisionOut | None
    open_items: list[OpenItem]


def _sub_out(s: SubmissionRecord) -> SubmissionOut:
    return SubmissionOut(id=s.id, ipo_id=s.ipo_id, submitted_by=s.submitted_by, snapshot_sha256=s.snapshot_sha256,
                         preparers=list(s.preparers), note=s.note, field_count=len(s.snapshot["fields"]),
                         created_at=s.created_at)


def _dec_out(d: DecisionRecord) -> DecisionOut:
    return DecisionOut(id=d.id, submission_id=d.submission_id, checker=d.checker_id,
                       decision="approved" if d.decision == "approved" else "returned", reason=d.reason,
                       created_at=d.created_at)


def _open_names(fields: list[ExtractedField]) -> list[dict]:
    return [{"field": f.field, "period": f.period, "version": f.version} for f in open_critical(fields)]


@router.post("/ipos/{ipo_id}/submissions", response_model=SubmissionOut, status_code=201)
def submit(ipo_id: UUID, body: SubmitIn, repo: RepoDep, audit: AuditDep, user: MakerDep) -> SubmissionOut:
    """Freeze the current fields and analyst inputs and ask a checker to approve them. Critical
    values still open are listed in the audit log when the maker chose to send them."""
    repo.get_ipo(ipo_id)
    fields = repo.latest_fields(ipo_id)
    try:
        sub = make_submission(ipo_id, fields, repo.latest_inputs(ipo_id), load_policy().version,
                              user.name, body.note, with_open_items=body.with_open_items)
    except ReviewError as exc:
        raise _fail(exc) from exc
    repo.add_submission(sub)
    audit.record(actor=user.name, role=user.role.value, action="submitted_for_approval", entity="ipo",
                 entity_id=str(ipo_id), after={"submission_id": str(sub.id), "snapshot_sha256": sub.snapshot_sha256,
                                              "fields": len(sub.snapshot["fields"]),
                                              "preparers": list(sub.preparers),
                                              "open_critical": _open_names(fields)}, reason=sub.note)
    return _sub_out(sub)


@router.post("/submissions/{submission_id}/decision", response_model=DecisionOut, status_code=201)
def decision(submission_id: UUID, body: DecisionIn, repo: RepoDep, audit: AuditDep, user: CheckerDep,
             checkpoints: CheckpointsDep) -> DecisionOut:
    """Approve, or return to the maker with a reason. Only a checker who prepared none of it."""
    sub = repo.get_submission(submission_id)
    state = current_approval(repo, sub.ipo_id)
    try:
        dec = decide(sub, repo.latest_submission(sub.ipo_id), repo.decision_for(sub.id), state.current_sha256,
                     checker=user.name, decision="approved" if body.decision == "approve" else "rejected",
                     reason=body.reason, critical_open=state.open_critical)
        repo.add_decision(dec)
    except ReviewError as exc:
        raise _fail(exc) from exc
    except AlreadyDecided as exc:
        raise HTTPException(status_code=409, detail="this submission was already decided") from exc
    audit.record(actor=user.name, role=user.role.value,
                 action="submission_approved" if dec.decision == "approved" else "submission_returned",
                 entity="ipo", entity_id=str(sub.ipo_id),
                 after={"submission_id": str(sub.id), "snapshot_sha256": sub.snapshot_sha256,
                        "maker": sub.submitted_by, "open_critical": _open_names(state.open_items)}, reason=dec.reason)
    if checkpoints is not None:  # sign the log's head, decision included, outside the database
        checkpoints.issue(audit)
    return _dec_out(dec)


@router.get("/ipos/{ipo_id}/approval", response_model=ApprovalOut)
def approval(ipo_id: UUID, repo: RepoDep, _user: UserDep) -> ApprovalOut:
    repo.get_ipo(ipo_id)
    s = current_approval(repo, ipo_id)
    return ApprovalOut(
        state=s.state, label=s.label, current_sha256=s.current_sha256,
        submission=_sub_out(s.submission) if s.submission else None,
        decision=_dec_out(s.decision) if s.decision else None,
        open_items=[OpenItem(field=f.field, period=f.period, confidence=f.confidence.value,
                             critical=f.criticality is Criticality.CRITICAL, why=list(f.checks_failed))
                    for f in s.open_items])
