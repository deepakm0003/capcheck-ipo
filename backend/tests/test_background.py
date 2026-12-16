"""AI TEXT for the note's background: written only over cited RHP passages, refused when it
carries a figure or a word of advice, stored AMBER for a person, and marked out of date when
the passages change."""

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.config import get_settings
from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.llm.background import (
    check_text,
    current,
    material_for,
    parse,
    to_fields,
    topics_with_material,
    write_background,
)
from capcheck.llm.gateway import LLMReply
from tests.test_label_check import job_setup, stub_analyse
from tests.test_llm_gateway import Fake, gateway

IPO, DOC = uuid4(), uuid4()


def passage(field, text, page, *, confidence=Confidence.GREEN, unit="text"):
    status = ValidationStatus.VERIFIED if confidence is Confidence.GREEN else ValidationStatus.NEEDS_REVIEW
    return ExtractedField(ipo_id=IPO, field=field, value=text, unit=unit, confidence=confidence, status=status,
                          source=SourceRef(document_id=DOC, file_name="rhp.pdf", page=page, quote=text[:200]))


FIELDS = [
    passage("passage_overview", "We design and build thermal imaging systems for defence customers.", 251),
    passage("strength_01", "Leading position in a growing market", 258),
    passage("strength_02", "Experienced management team", 259),
    passage("passage_strengths", "We believe the following strengths set us apart.", 258),
    passage("promoter_01_profile", "Anil Kumar, aged 50 years, is the Managing Director of our Company.", 323),
    passage("promoter_01_name", "Anil Kumar", 323),
    passage("passage_history", "Our Company was incorporated in Bengaluru.", 295, confidence=Confidence.AMBER),
    ExtractedField(ipo_id=IPO, field="pat", period="FY26", value=Decimal("508.80"), unit="INR million",
                   confidence=Confidence.GREEN, status=ValidationStatus.VERIFIED),
]
PROSE = "The company designs and builds thermal imaging systems for defence customers, and says it leads its market."


def reply(text):
    return LLMReply(json.dumps({"text": text}), 300, 40)


def test_material_is_only_verified_cited_text_passages():
    assert [f.field for f in material_for(FIELDS, "strengths")] == ["passage_strengths", "strength_01", "strength_02"]
    assert [f.field for f in material_for(FIELDS, "promoters")] == ["promoter_01_name", "promoter_01_profile"]
    assert material_for(FIELDS, "history") == []  # AMBER: not confirmed, so not material
    assert topics_with_material(FIELDS) == ["promoters", "overview", "strengths"]


@pytest.mark.parametrize("bad", [
    "Revenue grew to 3,626.48 million in FY26.", "The company was set up in 2003.", "It has two plants.",
    "Several hundred staff work there.", "We recommend the issue.", "The valuation looks attractive.",
    "The committee should invest.", "",
])
def test_guard_refuses_figures_number_words_and_advice(bad):
    assert check_text(bad)
    with pytest.raises(ValueError):
        parse({"text": bad})


def test_guard_passes_plain_prose_and_period_names_are_not_figures():
    assert check_text(PROSE) == []
    assert parse({"text": "  Profit  fell in FY26, the RHP says. "}) == "Profit fell in FY26, the RHP says."
    with pytest.raises(ValueError):
        parse({"text": PROSE, "extra": 1})


def test_write_background_sends_only_the_passages_and_keeps_good_replies():
    fake = Fake(replies=[reply(PROSE), reply("Anil Kumar is the managing director, the RHP says."),
                         reply("The company says it leads its market with 2 plants.")])
    gw, _ = gateway(fake)
    drafts, skipped = write_background(gw, FIELDS, ipo_id=IPO, classification="public", actor="maker.1")
    assert [d.topic for d in drafts] == ["promoters", "overview"] and list(skipped) == ["strengths"]
    assert "number guard" in skipped["strengths"]
    sent = "\n".join(r.user for r in fake.calls)
    assert "thermal imaging" in sent and "508.80" not in sent and "pat" not in sent
    assert all(r.task.startswith("background_") for r in fake.calls)


def test_ai_text_fields_are_amber_cite_pages_and_go_stale_when_material_changes():
    gw, _ = gateway(Fake(replies=[reply("Anil Kumar is the managing director."), reply(PROSE), reply(PROSE)]))
    drafts, _ = write_background(gw, FIELDS, ipo_id=IPO, classification="public", actor="maker.1")
    written = to_fields(drafts, ipo_id=IPO, document_id=DOC, file_name="rhp.pdf")
    overview = next(f for f in written if f.field == "ai_text_overview")
    assert overview.value == PROSE and overview.confidence is Confidence.AMBER
    assert overview.status is ValidationStatus.NEEDS_REVIEW and overview.created_by == "ai:fake-remote-model"
    assert overview.extractors == ("ai",) and overview.source.page == 251 and overview.unit == "text"
    strengths = next(f for f in written if f.field == "ai_text_strengths")
    assert "pages 258, 259" in strengths.note and "strength_02" in strengths.note
    text, material, fresh = current([*FIELDS, *written], "strengths")
    assert text is strengths and fresh and len(material) == 3
    changed = [f if f.field != "strength_02" else passage("strength_02", "A new title", 259) for f in FIELDS]
    _, _, fresh = current([*changed, *written], "strengths")
    assert not fresh
    assert current(FIELDS, "overview") == (None, material_for(FIELDS, "overview"), False)


def test_extraction_job_hands_passages_to_the_llm_worker_and_stores_the_text(tmp_path, monkeypatch):
    from capcheck.extract.verify import FieldResult
    from capcheck.pipeline.extraction import run_job, run_label_check_job
    from tests.test_verify import SPEC

    monkeypatch.setenv("CAPCHECK_AI_MODE", "remote")
    get_settings.cache_clear()
    repo, store, ipo, job = job_setup(tmp_path)
    from capcheck.domain.numbers import Unit
    from capcheck.extract.candidates import Candidate, FieldSpec

    cand = Candidate(id="c1", field="passage_overview", period=None, value=PROSE, placeholder=False, unit=Unit.TEXT,
                     printed=PROSE, page=251, bbox=(1.0, 1.0, 2.0, 2.0), quote=PROSE, section="OUR BUSINESS",
                     label="Overview")
    result = FieldResult("passage_overview", None, PROSE, Unit.TEXT, Confidence.GREEN, ValidationStatus.VERIFIED,
                         [cand], ["anchor", "verbatim"], [])
    spec = FieldSpec(id="passage_overview", kind="passage", unit="text", criticality="non_critical", sections=())
    analysis = stub_analyse([result])

    def analyse(data, doc_type, rules=None):
        a = analysis(data, doc_type, rules)
        a.specs = [*a.specs, spec]
        return a

    handed = []
    fake = Fake(replies=[reply("The company designs thermal imaging systems, it says.")])
    gw, audit = gateway(fake)
    run_job(job.id, repo=repo, store=store, audit=audit, analyse=analyse, after=handed.append)
    # a confidential document read for the same IPO: its passage must never reach the remote model
    private = "Board minutes: a confidential strategy passage that must stay inside the bank."
    repo.add_fields([ExtractedField(ipo_id=ipo.id, field="passage_strengths", value=private, unit="text",
                                    confidence=Confidence.GREEN, status=ValidationStatus.VERIFIED,
                                    source=SourceRef(document_id=uuid4(), file_name="drhp_confidential.pdf",
                                                     page=12, quote=private))], reason="another document")
    parsed = repo.get_job(job.id)
    assert handed == [job.id] and parsed.summary["ai_background"] == {"status": "queued", "topics": ["overview"]}
    assert parsed.summary["ai_label_check"]["status"] == "skipped"  # no table labels, but passages to write from
    run_label_check_job(job.id, repo=repo, audit=audit, gateway=gw)
    done = repo.get_job(job.id)
    assert done.summary["ai_background"]["status"] == "done" and done.summary["ai_background"]["topics"] == ["overview"]
    assert len(fake.calls) == 1 and private not in json.dumps([str(c) for c in fake.calls])
    assert not any(f.field == "ai_text_strengths" for f in repo.latest_fields(ipo.id))
    stored = next(f for f in repo.latest_fields(ipo.id) if f.field == "ai_text_overview")
    assert stored.confidence is Confidence.AMBER and stored.created_by.startswith("ai:") and stored.version == 1
    assert [e.action for e in audit.store.all()][-3:] == ["ai_label_check_finished", "llm_call",
                                                          "ai_background_finished"]
    assert SPEC["pat"].kind == "table"  # the passage spec is not a table spec: never sent to the label check
    get_settings.cache_clear()


def test_deterministic_mode_writes_no_text(tmp_path, monkeypatch):
    from capcheck.pipeline.extraction import run_job

    monkeypatch.setenv("CAPCHECK_AI_MODE", "deterministic_only")
    get_settings.cache_clear()
    repo, store, _, job = job_setup(tmp_path)
    handed = []
    run_job(job.id, repo=repo, store=store, audit=gateway()[1], analyse=stub_analyse([]), after=handed.append)
    assert handed == [] and repo.get_job(job.id).summary["ai_background"]["status"] == "skipped"
    get_settings.cache_clear()
