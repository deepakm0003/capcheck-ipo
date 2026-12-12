import json
from decimal import Decimal

import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.candidates import Candidate, load_specs
from capcheck.extract.verify import FieldResult
from capcheck.llm.label_check import apply_label_check, build_request, items_for, parser_for, run_label_check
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
    items = items_for([result("Restated Profit for the year"), result("Total comprehensive income")], SPECS)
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


def test_label_check_downgrades_but_never_upgrades():
    gw, _ = gateway(Fake(replies=[ok(json.dumps({"verdicts": [
        {"id": "L1", "verdict": "matches"}, {"id": "L2", "verdict": "does_not_match"}]}))]))
    good, wrong = result("Restated Profit for the year"), result("Total comprehensive income")
    amber = FieldResult("pat", "FY25", Decimal("1"), Unit.MILLION, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW,
                        [cand("Restated Profit for the year")], [], ["agreement: single location only"])
    outcome = run_label_check(gw, [good, wrong, amber], SPECS, ipo_id=IPO, classification="public", actor="a")
    out, downgraded = apply_label_check([good, wrong, amber], outcome)
    assert downgraded == 1
    assert out[0].confidence is Confidence.GREEN and any("agrees" in c for c in out[0].checks_passed)
    assert out[1].confidence is Confidence.AMBER and out[1].status is ValidationStatus.NEEDS_REVIEW
    assert "is not pat" in out[1].checks_failed[-1]
    assert out[2].confidence is Confidence.AMBER  # "matches" never raises confidence
    assert all(r.value == Decimal("508.80") for r in out[:2])  # values untouched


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

    return lambda data, doc_type: Analysis(1, SectionMap([], 0, 0), None, results, "fields_v1", 0.1, [], [])


def test_job_applies_label_check(tmp_path):
    from capcheck.pipeline.extraction import run_job

    repo, store, ipo, job = job_setup(tmp_path)
    reply = json.dumps({"verdicts": [{"id": "L1", "verdict": "does_not_match"}]})
    gw, audit = gateway(Fake(replies=[ok(reply)]))
    run_job(job.id, repo=repo, store=store, audit=audit, analyse=stub_analyse([result("Total comprehensive income")]),
            gateway=gw)
    done = repo.get_job(job.id)
    assert done.status == "done" and done.summary["ai_label_check"]["downgraded"] == 1
    pat = next(f for f in repo.latest_fields(ipo.id) if f.field == "pat")
    assert pat.confidence is Confidence.AMBER and pat.value == Decimal("508.80")


def test_job_without_ai_keeps_rules_result(tmp_path):
    from capcheck.pipeline.extraction import run_job

    repo, store, ipo, job = job_setup(tmp_path, classification="confidential")
    gw, audit = gateway(Fake(replies=[ok()]))  # remote only, and the document is confidential
    run_job(job.id, repo=repo, store=store, audit=audit, analyse=stub_analyse([result("Restated Profit")]),
            gateway=gw)
    done = repo.get_job(job.id)
    assert done.status == "done" and done.summary["ai_label_check"]["status"] == "skipped"
    assert "confidential" in done.summary["ai_label_check"]["reason"]
    assert next(f for f in repo.latest_fields(ipo.id) if f.field == "pat").confidence is Confidence.GREEN
