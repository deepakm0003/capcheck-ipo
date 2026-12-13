import json
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.config import get_settings
from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.extract.candidates import Candidate, load_specs
from capcheck.extract.verify import FieldResult
from capcheck.llm.label_check import (
    LabelCheckOutcome,
    build_request,
    downgrade_latest,
    items_from_map,
    label_map_for,
    parser_for,
)
from tests.test_llm_gateway import IPO, Fake, gateway, ok

# --- label check -----------------------------------------------------------------------

_, SPECS = load_specs("rhp")


def cand(label, cid="c1"):
    return Candidate(id=cid, field="pat", period="FY26", value=Decimal("508.80"), placeholder=False,
                     unit=Unit.MILLION, printed="508.80", page=334, bbox=(1, 2, 3, 4), quote="q", section="S",
                     label=label)


def result(label, confidence=Confidence.GREEN):
    return FieldResult("pat", "FY26", Decimal("508.80"), Unit.MILLION, confidence, ValidationStatus.VERIFIED,
                       [cand(label)], ["anchor"], [])


def test_label_request_allows_only_our_ids_and_verdicts():
    label_map = label_map_for([result("Restated Profit for the year"), result("Total comprehensive income")], SPECS)
    assert label_map == [["pat", "FY26", ["Restated Profit for the year"]],
                         ["pat", "FY26", ["Total comprehensive income"]]]
    items = items_from_map(label_map)
    req = build_request(items)
    entry = req.schema["properties"]["verdicts"]["items"]["properties"]
    assert entry["id"]["enum"] == ["L1", "L2"] and entry["verdict"]["enum"] == ["matches", "does_not_match", "unsure"]
    assert "Restated Profit for the year" in req.user and "<<END DATA-" in req.user
    parse = parser_for(items)
    assert parse({"verdicts": [{"id": "L1", "verdict": "matches"}, {"id": "L2", "verdict": "does_not_match"}]})
    for bad in ({"verdicts": [{"id": "L1", "verdict": "matches"}]},  # missing L2
                {"verdicts": [{"id": "L1", "verdict": "matches"}, {"id": "L9", "verdict": "matches"}]},
                {"verdicts": [{"id": "L1", "verdict": "508.80"}, {"id": "L2", "verdict": "matches"}]},
                {"verdicts": [{"id": "L1", "verdict": "matches", "value": "1"}, {"id": "L2", "verdict": "matches"}]}):
        with pytest.raises(ValueError):
            parse(bad)


def test_downgrade_only_green_machine_values_from_this_document():
    doc, other = uuid4(), uuid4()

    def rec(period, *, confidence=Confidence.GREEN, created_by="system", document=doc):
        return ExtractedField(ipo_id=IPO, field="pat", period=period, value=Decimal("1"), confidence=confidence,
                              status=ValidationStatus.VERIFIED, created_by=created_by,
                              source=SourceRef(document_id=document, file_name="f.pdf", page=1, quote="q"))

    latest = [rec("FY26"), rec("FY25", confidence=Confidence.AMBER), rec("FY24", created_by="maker.1"),
              rec("FY23", document=other), rec("FY22")]
    wrong, right = "Total comprehensive income", "Restated Profit for the year"
    label_map = [["pat", p, [wrong]] for p in ("FY26", "FY25", "FY24", "FY23")] + [["pat", "FY22", [right]]]
    items = items_from_map(label_map)
    outcome = LabelCheckOutcome({"L1": "does_not_match", "L2": "matches"}, items, "fake", "m")
    [down] = downgrade_latest(latest, label_map, outcome, doc)
    assert down.period == "FY26" and down.confidence is Confidence.AMBER and down.value == Decimal("1")
    assert down.id != latest[0].id and "is not pat" in down.checks_failed[-1] and down.reason


# --- extraction job integration --------------------------------------------------------


def job_setup(tmp_path, classification="public"):
    from capcheck.ingest.storage import LocalStore
    from capcheck.store.repo import DocumentRecord, InMemoryRepository, IPORecord, JobRecord

    repo, store = InMemoryRepository(), LocalStore(tmp_path)
    ipo = repo.create_ipo(IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="a"))
    store.put("sanitised/x.pdf", b"%PDF")
    doc = repo.add_document(DocumentRecord(ipo_id=ipo.id, file_name="rhp.pdf", doc_type="rhp",
                                           confidentiality=classification, sha256="x" * 64, size_bytes=4, page_count=1,
                                           original_key="originals/x.pdf", sanitised_key="sanitised/x.pdf",
                                           uploaded_by="a"))
    job = repo.create_job(JobRecord(ipo_id=ipo.id, document_id=doc.id, requested_by="maker.1"))
    return repo, store, ipo, job


def stub_analyse(results):
    from capcheck.pdf.sections import SectionMap
    from capcheck.pipeline.extraction import Analysis

    return lambda data, doc_type, rules=None: Analysis(1, SectionMap([], 0, 0), None, results, "fields_v1", 0.1, [], [])


def test_extraction_hands_labels_to_the_llm_step(tmp_path, monkeypatch):
    from capcheck.pipeline.extraction import run_job, run_label_check_job

    monkeypatch.setenv("CAPCHECK_AI_MODE", "remote")
    get_settings.cache_clear()
    repo, store, ipo, job = job_setup(tmp_path)
    reply = json.dumps({"verdicts": [{"id": "L1", "verdict": "does_not_match"}]})
    gw, audit = gateway(Fake(replies=[ok(reply)]))
    handed = []
    run_job(job.id, repo=repo, store=store, audit=audit, analyse=stub_analyse([result("Total comprehensive income")]),
            after=handed.append)
    parsed = repo.get_job(job.id)
    assert handed == [job.id] and parsed.summary["ai_label_check"] == {"status": "queued", "labels": 1}
    assert parsed.summary["label_map"] == [["pat", "FY26", ["Total comprehensive income"]]]
    assert next(f for f in repo.latest_fields(ipo.id) if f.field == "pat").confidence is Confidence.GREEN
    assert "label_map" not in audit.store.all()[-1].after  # labels stay on the job, not in the audit log

    run_label_check_job(job.id, repo=repo, audit=audit, gateway=gw)
    done = repo.get_job(job.id)
    assert done.status == "done" and done.summary["ai_label_check"]["downgraded"] == 1
    history = repo.field_history(ipo.id, "pat", "FY26")
    assert [(h.version, h.confidence) for h in history] == [(1, Confidence.GREEN), (2, Confidence.AMBER)]
    assert history[1].value == Decimal("508.80")
    assert [e.action for e in audit.store.all()][-2:] == ["llm_call", "ai_label_check_finished"]
    get_settings.cache_clear()


def test_confidential_document_keeps_rules_result(tmp_path):
    from capcheck.pipeline.extraction import run_job, run_label_check_job

    repo, store, ipo, job = job_setup(tmp_path, classification="confidential")
    gw, audit = gateway(Fake(replies=[ok()]))  # remote only, and the document is confidential
    run_job(job.id, repo=repo, store=store, audit=audit, analyse=stub_analyse([result("Restated Profit")]))
    run_label_check_job(job.id, repo=repo, audit=audit, gateway=gw)
    done = repo.get_job(job.id)
    assert done.status == "done" and done.summary["ai_label_check"]["status"] == "skipped"
    assert "confidential" in done.summary["ai_label_check"]["reason"]
    assert next(f for f in repo.latest_fields(ipo.id) if f.field == "pat").confidence is Confidence.GREEN


def test_ai_off_means_no_hand_over(tmp_path, monkeypatch):
    from capcheck.pipeline.extraction import run_job

    monkeypatch.setenv("CAPCHECK_AI_MODE", "deterministic_only")
    get_settings.cache_clear()
    repo, store, _, job = job_setup(tmp_path)
    handed = []
    run_job(job.id, repo=repo, store=store, audit=gateway()[1], analyse=stub_analyse([result("Restated Profit")]),
            after=handed.append)
    assert handed == [] and repo.get_job(job.id).summary["ai_label_check"]["status"] == "skipped"
    get_settings.cache_clear()
