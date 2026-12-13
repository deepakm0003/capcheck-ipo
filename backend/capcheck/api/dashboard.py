"""The signed-in home page: what has been done on each IPO and what still needs a person.
Everything here is counted from the records and the audit log; nothing is fixed text."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from capcheck.api.deps import AuditDep, RepoDep, StoreDep, UserDep
from capcheck.api.review import current_approval
from capcheck.audit.chain import verify_chain
from capcheck.domain.records import Confidence
from capcheck.extract.learning import RuleBook
from capcheck.review import reviewed_by_person

router = APIRouter(prefix="/api", tags=["dashboard"])

# Shown in the activity list. Sign-ins, document views and AI call records stay in the audit
# log but would crowd out the work itself.
ACTIVITY = {"ipo_created", "document_uploaded", "extraction_completed", "extraction_failed", "field_reviewed",
            "inputs_saved", "policy_evaluated", "submitted_for_approval", "submission_approved",
            "submission_returned", "working_exported", "note_exported", "rule_proposed", "rule_approved",
            "rule_rejected", "rule_withdrawn"}


class DocSummary(BaseModel):
    file_name: str
    doc_type: str
    page_count: int


class IpoSummary(BaseModel):
    id: UUID
    issuer_name: str
    board: str
    created_by: str
    created_at: datetime
    documents: list[DocSummary]
    counts: dict[str, int]  # GREEN / AMBER / RED
    reviewed: int  # values a person accepted or corrected
    open_items: int  # values still waiting for a person
    approval_state: str  # draft | submitted | approved | returned | stale
    approval_label: str
    last_activity: datetime | None


class Activity(BaseModel):
    ts: datetime
    actor: str
    role: str
    action: str
    ipo_id: UUID | None
    issuer_name: str | None
    detail: str | None


class Totals(BaseModel):
    ipos: int
    documents: int
    pages: int
    values: int
    green: int
    amber: int
    red: int
    reviewed: int
    open_items: int
    awaiting_checker: int
    approved: int


class DashboardOut(BaseModel):
    totals: Totals
    ipos: list[IpoSummary]
    activity: list[Activity]
    audit_ok: bool
    audit_checked: int
    rules_approved: int
    rules_proposed: int


def _detail(after: dict | None, reason: str | None) -> str | None:
    after = after or {}
    for key in ("file_name", "issuer_name", "field", "label"):
        if isinstance(after.get(key), str):
            return after[key]
    return reason


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(repo: RepoDep, audit: AuditDep, store: StoreDep, _user: UserDep) -> DashboardOut:
    events = audit.store.all()
    owner: dict[str, UUID] = {}  # entity id (IPO or document) -> IPO
    names: dict[UUID, str] = {}
    ipos: list[IpoSummary] = []
    for ipo in repo.list_ipos():
        names[ipo.id] = ipo.issuer_name
        owner[str(ipo.id)] = ipo.id
        docs = repo.list_documents(ipo.id)
        for d in docs:
            owner[str(d.id)] = ipo.id
        fields = repo.latest_fields(ipo.id)
        state = current_approval(repo, ipo.id)
        ipos.append(IpoSummary(
            id=ipo.id, issuer_name=ipo.issuer_name, board=ipo.board, created_by=ipo.created_by,
            created_at=ipo.created_at,
            documents=[DocSummary(file_name=d.file_name, doc_type=d.doc_type, page_count=d.page_count) for d in docs],
            counts={c.value: sum(1 for f in fields if f.confidence is c) for c in Confidence},
            reviewed=sum(1 for f in fields if reviewed_by_person(f)), open_items=len(state.open_items),
            approval_state=state.state, approval_label=state.label, last_activity=None,
        ))

    last: dict[UUID, datetime] = {}
    activity: list[Activity] = []
    for e in reversed(events):
        ipo_id = owner.get(e.entity_id or "") or _ipo_in(e.after)
        if ipo_id is not None and ipo_id not in last:
            last[ipo_id] = e.ts
        if e.action in ACTIVITY and len(activity) < 60:
            activity.append(Activity(ts=e.ts, actor=e.actor, role=e.role, action=e.action, ipo_id=ipo_id,
                                     issuer_name=names.get(ipo_id) if ipo_id else None,
                                     detail=_detail(e.after, e.reason)))
    ipos = [i.model_copy(update={"last_activity": last.get(i.id)}) for i in ipos]
    ipos.sort(key=lambda i: i.last_activity or i.created_at, reverse=True)

    chain = verify_chain(events)
    rules = RuleBook(store).load().rules
    totals = Totals(
        ipos=len(ipos), documents=sum(len(i.documents) for i in ipos),
        pages=sum(d.page_count for i in ipos for d in i.documents),
        values=sum(sum(i.counts.values()) for i in ipos),
        green=sum(i.counts["GREEN"] for i in ipos), amber=sum(i.counts["AMBER"] for i in ipos),
        red=sum(i.counts["RED"] for i in ipos), reviewed=sum(i.reviewed for i in ipos),
        open_items=sum(i.open_items for i in ipos),
        awaiting_checker=sum(1 for i in ipos if i.approval_state == "submitted"),
        approved=sum(1 for i in ipos if i.approval_state == "approved"),
    )
    return DashboardOut(totals=totals, ipos=ipos, activity=activity, audit_ok=chain.ok, audit_checked=chain.checked,
                        rules_approved=sum(1 for r in rules if r.status == "approved"),
                        rules_proposed=sum(1 for r in rules if r.status == "proposed"))


def _ipo_in(after: dict | None) -> UUID | None:
    raw = (after or {}).get("ipo_id")
    try:
        return UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
