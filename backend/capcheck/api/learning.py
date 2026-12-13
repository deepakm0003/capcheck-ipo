"""Routes for learning from corrections: a maker proposes a row name from a corrected value, a
checker decides. The rules are in capcheck.extract.learning."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from capcheck.api.deps import AuditDep, CheckerDep, MakerDep, RepoDep, StoreDep, UserDep
from capcheck.extract.learning import (
    Example,
    LearnedRule,
    LearningError,
    RuleBook,
    decide,
    find_rows,
    propose,
    spec_file,
    specs_for,
)
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.review import reviewed_by_person

router = APIRouter(prefix="/api", tags=["learning"])


def _fail(exc: LearningError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


class TeachIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str | None = Field(default=None, max_length=40)
    document_id: UUID
    page: int = Field(ge=1, le=5000)


class RulesOut(BaseModel):
    version: int
    rules: list[LearnedRule]


@router.post("/ipos/{ipo_id}/fields/{field_name}/teach", response_model=LearnedRule, status_code=201)
def teach(ipo_id: UUID, field_name: str, body: TeachIn, repo: RepoDep, store: StoreDep, audit: AuditDep,
          user: MakerDep) -> LearnedRule:
    """Propose the row that prints a value a person confirmed as another name for the field."""
    repo.get_ipo(ipo_id)
    history = repo.field_history(ipo_id, field_name, body.period)
    if not history:
        raise HTTPException(status_code=404, detail="no such field for this IPO and period")
    latest = history[-1]
    if latest.value is None or not reviewed_by_person(latest):
        raise HTTPException(status_code=409, detail="accept or correct the value first: only a value a person "
                                                    "confirmed can teach CapCheck")
    doc = repo.get_document(body.document_id)
    if doc.ipo_id != ipo_id:
        raise HTTPException(status_code=404, detail="no such document for this IPO")
    try:
        spec = spec_file(doc.doc_type)
        with PyMuPDFBackend(store.get(doc.sanitised_key or doc.original_key)) as pdf:
            if body.page > pdf.page_count():
                raise HTTPException(status_code=422, detail=f"the document has {pdf.page_count()} pages")
            page = pdf.read_page(body.page - 1)
        found = find_rows(page, latest.value, latest.unit, latest.period)
        if not found:
            raise HTTPException(status_code=422, detail=f"{latest.value} is not printed in a table row on page "
                                                        f"{body.page}: open the page that prints it and try again")
        if len({f.label for f in found}) > 1:
            raise HTTPException(status_code=422, detail="the value appears in more than one row on this page ("
                                + "; ".join(sorted({f.label for f in found})) + "): too ambiguous to learn from")
        book_store = RuleBook(store)
        book = book_store.load()
        hit = found[0]
        rule = propose(field=field_name, label=hit.label, spec=spec, specs=specs_for(doc.doc_type, book)[1],
                       book=book, user=user.name,
                       example=Example(ipo_id=ipo_id, document_id=doc.id, file_name=doc.file_name, page=body.page,
                                       period=hit.period, printed=hit.printed, quote=hit.quote))
        saved, sha = book_store.save(book.model_copy(update={"rules": [*book.rules, rule]}), book.version)
    except LearningError as exc:
        raise _fail(exc) from exc
    audit.record(actor=user.name, role=user.role.value, action="rule_proposed", entity="learned_rule",
                 entity_id=str(rule.id), after={"field": rule.field, "label": rule.label, "spec": rule.spec,
                                                "page": body.page, "rules_version": saved.version, "sha256": sha})
    return rule


@router.get("/learning/rules", response_model=RulesOut)
def list_rules(store: StoreDep, _user: UserDep) -> RulesOut:
    book = RuleBook(store).load()
    return RulesOut(version=book.version, rules=sorted(book.rules, key=lambda r: r.proposed_at, reverse=True))


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "withdraw"]
    reason: str | None = Field(default=None, max_length=1000)
    expected_version: int = Field(ge=0)


@router.post("/learning/rules/{rule_id}/decision", response_model=RulesOut)
def decide_rule(rule_id: UUID, body: DecisionIn, store: StoreDep, audit: AuditDep, user: CheckerDep) -> RulesOut:
    """A checker approves, rejects or withdraws a rule. Approved rules apply from the next extraction."""
    book_store = RuleBook(store)
    try:
        book = book_store.load()
        if book.version != body.expected_version:
            raise LearningError("the rules changed since you loaded them: reload and try again")
        saved, sha = book_store.save(decide(book, rule_id, user=user.name, decision=body.decision,
                                            reason=body.reason), book.version)
    except LearningError as exc:
        raise _fail(exc) from exc
    rule = saved.get(rule_id)
    audit.record(actor=user.name, role=user.role.value, action=f"rule_{rule.status}", entity="learned_rule",
                 entity_id=str(rule_id), before={"status": book.get(rule_id).status},
                 after={"status": rule.status, "field": rule.field, "label": rule.label,
                        "rules_version": saved.version, "sha256": sha}, reason=body.reason)
    return RulesOut(version=saved.version, rules=sorted(saved.rules, key=lambda r: r.proposed_at, reverse=True))
