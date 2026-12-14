"""Extraction pipeline: sanitised PDF -> pages -> sections -> candidates -> verified fields.

Runs in the parsing worker (no internet access). The job record tracks progress; the
fields themselves are written as append-only versions.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from capcheck.config import AIMode, get_settings
from capcheck.domain.records import Confidence, ExtractedField, ValidationStatus
from capcheck.extract.basis import BasisStatement, find_basis_statement
from capcheck.extract.basis_tables import finish_basis, read_basis_tables
from capcheck.extract.candidates import FieldSpec, extract_candidates
from capcheck.extract.learning import RuleBook, RuleSet, specs_for
from capcheck.extract.passages import read_passages
from capcheck.extract.verify import FieldResult, to_records, verify
from capcheck.llm.background import to_fields, topics_with_material, write_background
from capcheck.llm.gateway import AIUnavailable, Gateway, build_gateway
from capcheck.llm.label_check import ask, downgrade_latest, items_from_map, label_map_for
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap, locate_sections
from capcheck.review import reviewed_by_person

log = logging.getLogger(__name__)


@dataclass
class Analysis:
    page_count: int
    sections: SectionMap
    basis: BasisStatement | None
    results: list[FieldResult]
    spec_version: str
    seconds: float
    pages_needing_ocr: list[int]
    hidden_text_pages: list[int]
    extra_specs: list[FieldSpec] = field(default_factory=list)  # fields found at run time (one set per peer)

    def summary(self) -> dict:
        tiers = Counter(r.confidence.value for r in self.results)
        return {
            "fields_version": self.spec_version,
            "pages": self.page_count,
            "seconds": round(self.seconds, 1),
            "sections_found": len(self.sections.sections),
            "sections_unconfirmed": [s.title for s in self.sections.unverified],
            "basis_statement_page": self.basis.page if self.basis else None,
            "standalone_periods": sorted(self.basis.standalone_periods) if self.basis else [],
            "GREEN": tiers.get("GREEN", 0),
            "AMBER": tiers.get("AMBER", 0),
            "RED": tiers.get("RED", 0),
            "pages_needing_ocr": self.pages_needing_ocr,
            "pages_with_hidden_text_removed": self.hidden_text_pages,
        }


def analyse_pdf(data: bytes, doc_type: str = "rhp", rules: RuleSet | None = None) -> Analysis:
    started = time.perf_counter()
    with PyMuPDFBackend(data) as backend:
        pages = [backend.read_page(i) for i in range(backend.page_count())]
    version, specs = specs_for(doc_type, rules)
    if doc_type in {"rhp", "drhp"}:
        sections = locate_sections(pages)
        basis = find_basis_statement(pages, sections)
    else:  # short documents (price band advertisement): no contents page, search every page
        sections, basis = SectionMap([], 0, 0), None
    candidates = extract_candidates(pages, sections, specs)
    extra: list[FieldSpec] = []
    tables = None
    if doc_type in {"rhp", "drhp"}:  # peer comparison, EPS, RoNW and NAV tables in Basis for Offer Price
        tables = read_basis_tables(pages, sections)
        for name, found in tables.candidates.items():
            candidates[name] = candidates.get(name, []) + found
        extra = tables.specs
    results = verify([*specs, *extra], candidates, pages, basis)
    if tables is not None:
        results += tables.text_results
        extra = extra + tables.text_specs
        finish_basis(results, tables)
    if doc_type in {"rhp", "drhp"}:  # verbatim prose and people for the IC note
        prose = read_passages(pages, sections)
        results += prose.results
        extra = extra + prose.specs
    return Analysis(
        page_count=len(pages), sections=sections, basis=basis, results=results, spec_version=version,
        seconds=time.perf_counter() - started,
        pages_needing_ocr=[p.number for p in pages if p.needs_ocr],
        hidden_text_pages=[p.number for p in pages if p.hidden],
        extra_specs=extra,
    )


def keep_stated_values(repo, ipo_id: UUID, records: list[ExtractedField]) -> list[ExtractedField]:
    """A field printed as [●] never supersedes a value another document states: the RHP is
    filed before pricing, so re-reading it must not erase the price band advertisement."""
    latest = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    return [
        r for r in records
        if not (r.status is ValidationStatus.MISSING and (prev := latest.get((r.field, r.period)))
                and prev.value is not None)
    ]


def respect_reviews(repo, ipo_id: UUID, records: list[ExtractedField]) -> list[ExtractedField]:
    """A value a person reviewed is not replaced silently by a later machine reading. The same
    value adds nothing; a different value is stored for review (AMBER), naming who confirmed what."""
    latest = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    out = []
    for r in records:
        prev = latest.get((r.field, r.period))
        if prev is None or not reviewed_by_person(prev):
            out.append(r)
        elif r.value != prev.value:
            out.append(r.model_copy(update={
                "confidence": Confidence.AMBER, "status": ValidationStatus.NEEDS_REVIEW,
                "checks_failed": (*r.checks_failed, f"differs from {prev.value} confirmed by {prev.created_by}")}))
    return out


def _default_gateway(audit) -> Gateway | None:
    settings = get_settings()
    if not (ai_check_enabled() or ai_background_enabled()):
        return None
    return build_gateway(settings, audit)


def ai_check_enabled() -> bool:
    s = get_settings()
    return s.ai_label_check and s.ai_mode is not AIMode.DETERMINISTIC_ONLY


def ai_background_enabled() -> bool:
    s = get_settings()
    return s.ai_background and s.ai_mode is not AIMode.DETERMINISTIC_ONLY


def run_job(job_id: UUID, *, repo, store, audit,
            analyse: Callable[[bytes, str, RuleSet | None], Analysis] = analyse_pdf,
            after: Callable[[UUID], None] | None = None) -> None:
    """Rules extraction. Runs in the parsing worker, which has no internet access. When the AI
    label check is on and there are labels to check, `after` hands the job to the LLM worker."""
    job = repo.update_job(job_id, status="running")
    try:
        doc = repo.get_document(job.document_id)
        data = store.get(doc.sanitised_key or doc.original_key)  # parse the copy without active content
        rules = RuleBook(store).load()  # row names checkers approved from earlier corrections
        analysis = analyse(data, doc.doc_type, rules)
        _, specs = specs_for(doc.doc_type, rules)
        specs = [*specs, *analysis.extra_specs]
        records = to_records(analysis.results, specs, doc.ipo_id, doc.id, doc.file_name)
        records = respect_reviews(repo, doc.ipo_id, keep_stated_values(repo, doc.ipo_id, records))
        repo.add_fields(records, reason=f"extraction job {job_id}")
        label_map = label_map_for(analysis.results, specs)
        if not ai_check_enabled():
            ai = {"status": "skipped", "reason": "AI label check switched off"}
        elif not label_map:
            ai = {"status": "skipped", "reason": "no table labels to check"}
        else:
            ai = {"status": "queued", "labels": len(items_from_map(label_map))}
        topics = topics_with_material(records)
        if not ai_background_enabled():
            background = {"status": "skipped", "reason": "AI background text switched off"}
        elif not topics:
            background = {"status": "skipped", "reason": "no RHP passages to write from"}
        else:
            background = {"status": "queued", "topics": topics}
        summary = {**analysis.summary(), "ai_label_check": ai, "ai_background": background}
        repo.update_job(job_id, status="done", summary={**summary, "label_map": label_map},
                        finished_at=datetime.now(UTC))
        audit.record(actor=job.requested_by, role="maker", action="extraction_completed", entity="document",
                     entity_id=str(doc.id), after=summary)
    except Exception as exc:  # noqa: BLE001 - every failure must be recorded on the job
        log.exception("extraction job %s failed", job_id)
        message = f"{type(exc).__name__}: {exc}"[:500]
        repo.update_job(job_id, status="failed", error=message, finished_at=datetime.now(UTC))
        audit.record(actor=job.requested_by, role="maker", action="extraction_failed", entity="document",
                     entity_id=str(job.document_id), after={"error": message})
        return
    if (ai["status"] == "queued" or background["status"] == "queued") and after is not None:
        after(job_id)


def run_label_check_job(job_id: UUID, *, repo, audit, gateway: Gateway | None | bool = True) -> None:
    """Second reader, in the LLM worker. Any failure leaves the rules result as it is: AI is
    never required. gateway=True builds the configured gateway; None or False skips."""
    job = repo.get_job(job_id)
    doc = repo.get_document(job.document_id)
    label_map = (job.summary or {}).get("label_map") or []
    items = items_from_map(label_map)
    gw = _default_gateway(audit) if gateway is True else (gateway or None)
    if gw is None:
        ai = {"status": "skipped", "reason": "AI label check switched off"}
    elif not items:
        ai = {"status": "skipped", "reason": "no table labels to check"}
    else:
        try:
            outcome = ask(gw, items, ipo_id=doc.ipo_id, classification=doc.confidentiality, actor=job.requested_by)
        except AIUnavailable as exc:
            ai = {"status": "skipped", "reason": str(exc)[:300]}
        except Exception as exc:  # noqa: BLE001 - AI is optional; record and carry on
            log.exception("label check for job %s failed", job_id)
            ai = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"[:300]}
        else:
            downgraded = downgrade_latest(repo.latest_fields(doc.ipo_id), label_map, outcome, doc.id)
            repo.add_fields(downgraded, reason=f"AI label check for extraction job {job_id}")
            rejected = sorted({i.label for i in outcome.items if outcome.verdicts[i.id] == "does_not_match"})
            ai = {"status": "done", "provider": outcome.provider, "model": outcome.model, "labels": len(items),
                  "downgraded": len(downgraded), "labels_rejected": rejected[:20]}
    repo.update_job(job_id, summary={**(job.summary or {}), "ai_label_check": ai})
    audit.record(actor=job.requested_by, role="maker", action="ai_label_check_finished", entity="document",
                 entity_id=str(doc.id), after={"job_id": str(job_id), **ai})
    _write_background(job_id, repo=repo, audit=audit, gateway=gw)


def _write_background(job_id: UUID, *, repo, audit, gateway: Gateway | None) -> None:
    """AI TEXT for the note's background, in the LLM worker after the label check. Replies with
    a figure or a word of advice are refused by the guard; any failure leaves the passages as
    printed for the note to use."""
    job = repo.get_job(job_id)
    doc = repo.get_document(job.document_id)
    background = (job.summary or {}).get("ai_background") or {}
    if background.get("status") != "queued":
        return
    if gateway is None:
        background = {"status": "skipped", "reason": "AI background text switched off"}
    else:
        try:
            drafts, skipped = write_background(gateway, repo.latest_fields(doc.ipo_id), ipo_id=doc.ipo_id,
                                               classification=doc.confidentiality, actor=job.requested_by)
        except Exception as exc:  # noqa: BLE001 - AI is optional; record and carry on
            log.exception("background text for job %s failed", job_id)
            background = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"[:300]}
        else:
            written = to_fields(drafts, ipo_id=doc.ipo_id, document_id=doc.id, file_name=doc.file_name)
            repo.add_fields(written, reason=f"AI background text for extraction job {job_id}")
            background = {"status": "done" if written else "skipped", "topics": [d.topic for d in drafts],
                          "skipped": skipped, "model": drafts[0].model if drafts else None}
    repo.update_job(job_id, summary={**(job.summary or {}), "ai_background": background})
    audit.record(actor=job.requested_by, role="maker", action="ai_background_finished", entity="document",
                 entity_id=str(doc.id), after={"job_id": str(job_id), **background})


def run_job_by_id(job_id: str) -> None:
    """Entry point for the parsing worker (RQ queue "parse")."""
    from capcheck.pipeline.jobs import enqueue_label_check
    from capcheck.services import get_audit_log, get_repo, get_store

    run_job(UUID(job_id), repo=get_repo(), store=get_store(), audit=get_audit_log(), after=enqueue_label_check)


def run_label_check_by_id(job_id: str) -> None:
    """Entry point for the LLM worker (RQ queue "llm")."""
    from capcheck.services import get_audit_log, get_repo

    run_label_check_job(UUID(job_id), repo=get_repo(), audit=get_audit_log())
