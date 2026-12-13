"""CapCheck learns row names from corrections only through a checker, and the next extraction uses
what was approved."""

from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from capcheck.api import main
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.learning import (
    Example,
    LearningError,
    RuleBook,
    RuleSet,
    decide,
    find_rows,
    propose,
    specs_for,
)
from capcheck.ingest.storage import LocalStore
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pipeline.extraction import analyse_pdf
from capcheck.store.repo import DocumentRecord
from tests.helpers import new_ipo, sign_in
from tests.learning_pdf import statement_pdf
from tests.test_working import IPO, fld

LABEL = "revenue from contracts with customers"


def example():
    from uuid import uuid4

    return Example(ipo_id=IPO, document_id=uuid4(), file_name="RHP.pdf", page=1, period="FY26",
                   printed="3,626.48", quote="Revenue from contracts with customers 3,626.48")


def revenue_spec(rules=None):
    return next(s for s in specs_for("rhp", rules)[1] if s.id == "revenue_from_operations")


def test_approved_name_is_used_and_versioned():
    assert not revenue_spec().label.match(LABEL)
    rule = propose(field="revenue_from_operations", label=LABEL, spec="fields_v1.yaml", specs=specs_for("rhp", None)[1],
                   book=RuleSet(), user="maker.1", example=example())
    book = RuleSet(version=3, rules=[rule])
    assert not revenue_spec(book).label.match(LABEL)  # proposed only: not used yet
    book = decide(book, rule.id, user="checker.1", decision="approve", reason=None)
    assert revenue_spec(book).label.match(LABEL)
    assert revenue_spec(book).label.match("Revenue from operations")  # the original name still works
    assert specs_for("rhp", book)[0] == "fields_v1+learned.v3"
    assert specs_for("price_band_ad", book)[0] == "price_band_ad_v1"  # other specifications untouched


def test_extraction_finds_the_row_only_after_approval():
    data = statement_pdf()
    with PyMuPDFBackend(data) as pdf:
        page = pdf.read_page(1)
    [hit] = find_rows(page, Decimal("3626.48"), "INR million", "FY26")
    assert hit.label == LABEL and hit.printed == "3,626.48"
    assert find_rows(page, Decimal("3626.48"), "INR million", "FY25") == []  # wrong column: no match

    def revenue(rules):
        analysis = analyse_pdf(data, "rhp", rules)
        found = {r.period: r.value for r in analysis.results if r.field == "revenue_from_operations"}
        return analysis.spec_version, found.get("FY26")

    rule = propose(field="revenue_from_operations", label=hit.label, spec="fields_v1.yaml",
                   specs=specs_for("rhp", None)[1], book=RuleSet(), user="maker.1", example=example())
    proposed = RuleSet(version=1, rules=[rule])
    assert revenue(None) == ("fields_v1", None)
    assert revenue(proposed) == ("fields_v1", None)
    approved = decide(proposed, rule.id, user="checker.1", decision="approve", reason=None)
    assert revenue(approved) == ("fields_v1+learned.v1", Decimal("3626.48"))


@pytest.mark.parametrize(("label", "why"), [
    ("total income", "already belong to total_income"),  # one name must never mean two fields
    ("revenue from operations", "already reads rows"),
    ("ab", "too short"),
])
def test_unsafe_names_are_refused(label, why):
    with pytest.raises(LearningError, match=why):
        propose(field="revenue_from_operations", label=label, spec="fields_v1.yaml",
                specs=specs_for("rhp", None)[1], book=RuleSet(), user="maker.1", example=example())


def test_only_another_person_can_decide_and_withdrawal_needs_a_reason():
    rule = propose(field="revenue_from_operations", label=LABEL, spec="fields_v1.yaml", specs=specs_for("rhp", None)[1],
                   book=RuleSet(), user="maker.1", example=example())
    book = RuleSet(rules=[rule])
    with pytest.raises(LearningError, match="cannot decide"):
        decide(book, rule.id, user="maker.1", decision="approve", reason=None)
    book = decide(book, rule.id, user="checker.1", decision="approve", reason=None)
    with pytest.raises(LearningError, match="reason"):
        decide(book, rule.id, user="checker.1", decision="withdraw", reason="no")
    book = decide(book, rule.id, user="checker.1", decision="withdraw", reason="row also holds grants in aid")
    assert not revenue_spec(book).label.match(LABEL)


def test_rule_sets_are_versioned_files(tmp_path):
    store = LocalStore(tmp_path)
    book = RuleBook(store)
    assert book.load().version == 0
    rule = propose(field="revenue_from_operations", label=LABEL, spec="fields_v1.yaml", specs=specs_for("rhp", None)[1],
                   book=RuleSet(), user="maker.1", example=example())
    saved, sha = book.save(RuleSet(rules=[rule]), expected_version=0)
    assert saved.version == 1 and len(sha) == 64 and (tmp_path / "learning" / "rules_v1.json").exists()
    with pytest.raises(LearningError, match="changed"):
        book.save(RuleSet(rules=[]), expected_version=0)  # someone else saved first


def test_teach_and_approve_through_the_api(env):
    maker, repo, audit, tmp_path = env
    ipo = UUID(new_ipo(maker))
    store = LocalStore(tmp_path)
    store.put("sanitised/statement.pdf", statement_pdf())
    doc = repo.add_document(DocumentRecord(
        ipo_id=ipo, file_name="Other_RHP.pdf", doc_type="rhp", confidentiality="public", sha256="ab" * 32,
        size_bytes=1, page_count=2, original_key="sanitised/statement.pdf", sanitised_key="sanitised/statement.pdf",
        uploaded_by="maker.1"))
    missing = fld("revenue_from_operations", None, "FY26", "INR million", confidence=Confidence.RED,
                  status=ValidationStatus.MISSING).model_copy(update={"ipo_id": ipo})
    repo.add_fields([missing], reason="extraction")
    url = f"/api/ipos/{ipo}/fields/revenue_from_operations"
    body = {"period": "FY26", "document_id": str(doc.id), "page": 2}

    assert maker.post(f"{url}/teach", json=body).status_code == 409  # nothing confirmed yet
    r = maker.post(f"{url}/review", json={"period": "FY26", "expected_version": 1, "action": "correct",
                                         "value": "3626.48", "reason": "statement of profit and loss prints it"})
    assert r.status_code == 200, r.text
    assert maker.post(f"{url}/teach", json={**body, "page": 3}).status_code == 422  # no such page
    r = maker.post(f"{url}/teach", json=body)
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule["label"] == LABEL and rule["status"] == "proposed" and rule["example"]["printed"] == "3,626.48"

    decision = f"/api/learning/rules/{rule['id']}/decision"
    assert maker.post(decision, json={"decision": "approve", "expected_version": 1}).status_code == 403
    checker = sign_in(TestClient(main.app, headers={"X-Requested-With": "capcheck"}), "checker.1")
    assert checker.post(decision, json={"decision": "approve", "expected_version": 0}).status_code == 409  # stale
    r = checker.post(decision, json={"decision": "approve", "expected_version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["rules"][0]["decided_by"] == "checker.1"
    assert revenue_spec(RuleBook(store).load()).label.match(LABEL)

    actions = [e.action for e in audit.store.all()]
    assert "rule_proposed" in actions and "rule_approved" in actions
