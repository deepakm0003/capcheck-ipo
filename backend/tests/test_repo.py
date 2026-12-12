"""Contract tests: the in-memory and PostgreSQL repositories must behave the same."""

from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.store.repo import (
    AlreadyDecided,
    AnalystInputsRecord,
    DecisionRecord,
    DocumentRecord,
    DuplicateDocument,
    InMemoryRepository,
    IPORecord,
    JobRecord,
    NotFound,
    SubmissionRecord,
)


@pytest.fixture(params=["memory", "postgres"])
def repo(request):
    if request.param == "memory":
        return InMemoryRepository()
    from capcheck.store.sql import SqlRepository

    _, app = request.getfixturevalue("engines")
    return SqlRepository(app)


def setup_ipo(repo):
    ipo = repo.create_ipo(IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard",
                                    created_by="analyst-1"))
    doc = repo.add_document(DocumentRecord(
        ipo_id=ipo.id, file_name="Tonbo_RHP.pdf", doc_type="rhp", confidentiality="public",
        sha256=uuid4().hex + uuid4().hex, size_bytes=8372803, page_count=554,
        original_key="originals/x.pdf", sanitised_key="sanitised/x.pdf", uploaded_by="analyst-1"))
    return ipo, doc


def field(ipo_id, doc, name="pat", period="FY26", value="508.80", page=94, confidence=Confidence.GREEN):
    return ExtractedField(
        ipo_id=ipo_id, field=name, period=period, value=Decimal(value), unit="INR million",
        source=SourceRef(document_id=doc.id, file_name=doc.file_name, page=page, bbox=(1, 2, 3, 4),
                         quote=f"PAT {value}"),
        extractors=("rules",), confidence=confidence, status=ValidationStatus.VERIFIED,
        checks_passed=("anchor",), note="n")


def test_ipo_and_documents(repo):
    ipo, doc = setup_ipo(repo)
    assert repo.get_ipo(ipo.id).issuer_name == "Tonbo Imaging India Limited"
    assert [d.id for d in repo.list_documents(ipo.id)] == [doc.id]
    with pytest.raises(NotFound):
        repo.get_ipo(uuid4())


def test_same_file_twice_is_rejected(repo):
    ipo, doc = setup_ipo(repo)
    again = DocumentRecord(ipo_id=ipo.id, file_name="copy.pdf", doc_type="rhp", confidentiality="public",
                           sha256=doc.sha256, size_bytes=1, page_count=1, original_key="k", sanitised_key=None,
                           uploaded_by="analyst-1")
    with pytest.raises(DuplicateDocument) as exc:
        repo.add_document(again)
    assert exc.value.existing.id == doc.id


def test_fields_per_period_and_round_trip(repo):
    ipo, doc = setup_ipo(repo)
    repo.add_fields([field(ipo.id, doc, period="FY26", value="508.80"),
                     field(ipo.id, doc, period="FY25", value="727.57"),
                     field(ipo.id, doc, name="face_value", period=None, value="2")], reason="run 1")
    latest = {(f.field, f.period): f for f in repo.latest_fields(ipo.id)}
    assert set(latest) == {("pat", "FY26"), ("pat", "FY25"), ("face_value", None)}
    pat = latest[("pat", "FY26")]
    assert pat.value == Decimal("508.80") and pat.version == 1
    assert pat.source.page == 94 and pat.source.file_name == "Tonbo_RHP.pdf" and pat.source.bbox == (1, 2, 3, 4)
    assert pat.checks_passed == ("anchor",) and pat.note == "n"


def test_rerun_creates_new_versions_not_updates(repo):
    ipo, doc = setup_ipo(repo)
    first = repo.add_fields([field(ipo.id, doc, value="508.80")], reason="run 1")[0]
    second = repo.add_fields([field(ipo.id, doc, value="508.81", page=334, confidence=Confidence.AMBER)],
                             reason="re-extraction")[0]
    assert second.version == 2 and second.supersedes_id == first.id and second.reason == "re-extraction"
    history = repo.field_history(ipo.id, "pat", "FY26")
    assert [h.value for h in history] == [Decimal("508.80"), Decimal("508.81")]
    assert repo.latest_fields(ipo.id)[0].value == Decimal("508.81")


def test_jobs(repo):
    ipo, doc = setup_ipo(repo)
    job = repo.create_job(JobRecord(ipo_id=ipo.id, document_id=doc.id, requested_by="analyst-1"))
    repo.update_job(job.id, status="done", summary={"GREEN": 81})
    got = repo.get_job(job.id)
    assert got.status == "done" and got.summary == {"GREEN": 81}


def test_analyst_inputs_are_versioned(repo):
    ipo, _ = setup_ipo(repo)
    assert repo.latest_inputs(ipo.id) is None
    first = repo.add_inputs(AnalystInputsRecord(ipo_id=ipo.id, values={"rating": "CRISIL A+"}, created_by="m1"))
    second = repo.add_inputs(AnalystInputsRecord(ipo_id=ipo.id, values={"rating": "CRISIL A"}, created_by="m1",
                                                 reason="rating revised"))
    assert (first.version, second.version, second.supersedes_id) == (1, 2, first.id)
    latest = repo.latest_inputs(ipo.id)
    assert latest.values == {"rating": "CRISIL A"} and latest.version == 2


def test_submissions_and_one_decision_each(repo):
    ipo, _ = setup_ipo(repo)
    sub = repo.add_submission(SubmissionRecord(ipo_id=ipo.id, submitted_by="m1", snapshot={"fields": [["pat", "FY26"]]},
                                               snapshot_sha256="a" * 64, preparers=("m1", "m2"), note="ready"))
    assert repo.get_submission(sub.id).preparers == ("m1", "m2")
    assert repo.latest_submission(ipo.id).id == sub.id and repo.decision_for(sub.id) is None
    dec = repo.add_decision(DecisionRecord(submission_id=sub.id, ipo_id=ipo.id, maker_id="m1", checker_id="c1",
                                           decision="approved"))
    assert repo.decision_for(sub.id).checker_id == "c1" and dec.decision == "approved"
    with pytest.raises(AlreadyDecided):
        repo.add_decision(DecisionRecord(submission_id=sub.id, ipo_id=ipo.id, maker_id="m1", checker_id="c2",
                                         decision="approved"))
    with pytest.raises(NotFound):
        repo.get_submission(uuid4())
