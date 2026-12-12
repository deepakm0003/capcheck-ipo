"""Extraction pipeline: sanitised PDF -> pages -> sections -> candidates -> verified fields.

Runs in the parsing worker (no internet access). The job record tracks progress; the
fields themselves are written as append-only versions.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from capcheck.config import AIMode, get_settings
from capcheck.domain.records import Confidence, ExtractedField, ValidationStatus
from capcheck.extract.basis import BasisStatement, find_basis_statement
from capcheck.extract.candidates import extract_candidates, load_specs
from capcheck.extract.verify import FieldResult, to_records, verify
from capcheck.llm.gateway import AIUnavailable, Gateway, build_gateway
from capcheck.llm.label_check import apply_label_check, run_label_check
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


def analyse_pdf(data: bytes, doc_type: str = "rhp") -> Analysis:
    started = time.perf_counter()
    with PyMuPDFBackend(data) as backend:
        pages = [backend.read_page(i) for i in range(backend.page_count())]
    version, specs = load_specs(doc_type)
    if doc_type in {"rhp", "drhp"}:
        sections = locate_sections(pages)
        basis = find_basis_statement(pages, sections)
    else:  # short documents (price band advertisement): no contents page, search every page
        sections, basis = SectionMap([], 0, 0), None
    results = verify(specs, extract_candidates(pages, sections, specs), pages, basis)
    return Analysis(
        page_count=len(pages), sections=sections, basis=basis, results=results, spec_version=version,
        seconds=time.perf_counter() - started,
        pages_needing_ocr=[p.number for p in pages if p.needs_ocr],
        hidden_text_pages=[p.number for p in pages if p.hidden],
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
    if not settings.ai_label_check or settings.ai_mode is AIMode.DETERMINISTIC_ONLY:
        return None
    return build_gateway(settings, audit)


def ai_label_check(gateway: Gateway | None, analysis: Analysis, specs, *, ipo_id: UUID, classification: str,
                   actor: str) -> tuple[Analysis, dict]:
    """Second reader. Any failure leaves the rules result unchanged: AI is never required."""
    if gateway is None:
        return analysis, {"status": "skipped", "reason": "AI label check switched off"}
    try:
        outcome = run_label_check(gateway, analysis.results, specs, ipo_id=ipo_id, classification=classification,
                                  actor=actor)
    except AIUnavailable as exc:
        return analysis, {"status": "skipped", "reason": str(exc)[:300]}
    if outcome is None:
        return analysis, {"status": "skipped", "reason": "no table labels to check"}
    results, downgraded = apply_label_check(analysis.results, outcome)
    disagreed = sorted({i.label for i in outcome.items if outcome.verdicts[i.id] == "does_not_match"})
    return replace(analysis, results=results), {
        "status": "done", "provider": outcome.provider, "model": outcome.model, "labels": len(outcome.items),
        "downgraded": downgraded, "labels_rejected": disagreed[:20]}


def run_job(job_id: UUID, *, repo, store, audit, analyse: Callable[[bytes, str], Analysis] = analyse_pdf,
            gateway: Gateway | None | bool = True) -> None:
    """gateway=True builds the configured gateway; None or False runs without AI."""
    job = repo.update_job(job_id, status="running")
    try:
        doc = repo.get_document(job.document_id)
        data = store.get(doc.sanitised_key or doc.original_key)  # parse the copy without active content
        analysis = analyse(data, doc.doc_type)
        _, specs = load_specs(doc.doc_type)
        gw = _default_gateway(audit) if gateway is True else (gateway or None)
        analysis, ai = ai_label_check(gw, analysis, specs, ipo_id=doc.ipo_id, classification=doc.confidentiality,
                                      actor=job.requested_by)
        records = to_records(analysis.results, specs, doc.ipo_id, doc.id, doc.file_name)
        records = respect_reviews(repo, doc.ipo_id, keep_stated_values(repo, doc.ipo_id, records))
        repo.add_fields(records, reason=f"extraction job {job_id}")
        summary = {**analysis.summary(), "ai_label_check": ai}
        repo.update_job(job_id, status="done", summary=summary, finished_at=datetime.now(UTC))
        audit.record(actor=job.requested_by, role="maker", action="extraction_completed", entity="document",
                     entity_id=str(doc.id), after=summary)
    except Exception as exc:  # noqa: BLE001 - every failure must be recorded on the job
        log.exception("extraction job %s failed", job_id)
        message = f"{type(exc).__name__}: {exc}"[:500]
        repo.update_job(job_id, status="failed", error=message, finished_at=datetime.now(UTC))
        audit.record(actor=job.requested_by, role="maker", action="extraction_failed", entity="document",
                     entity_id=str(job.document_id), after={"error": message})


def run_job_by_id(job_id: str) -> None:
    """Entry point for the RQ worker."""
    from capcheck.services import get_audit_log, get_repo, get_store

    run_job(UUID(job_id), repo=get_repo(), store=get_store(), audit=get_audit_log())
