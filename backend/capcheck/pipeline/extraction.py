"""Extraction pipeline: sanitised PDF -> pages -> sections -> candidates -> verified fields.

Runs in the parsing worker (no internet access). The job record tracks progress; the
fields themselves are written as append-only versions.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from uuid import UUID

from capcheck.config import AIMode, get_settings
from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ExtractedField, SourceReading, ValidationStatus
from capcheck.domain.sources import OCR_RANK, ordered, suggestion_text
from capcheck.domain.sources import rank as source_rank
from capcheck.extract.anchor import (
    AnchorTable,
    apply_row_checks,
    category_results,
    read_anchor_tables,
    table_candidates,
)
from capcheck.extract.basis import BasisStatement, consolidated_pages, find_basis_statement, neutral_pages
from capcheck.extract.basis_tables import finish_basis, read_basis_tables
from capcheck.extract.candidates import FieldSpec, extract_candidates, page_tables, text_key
from capcheck.extract.learning import RuleBook, RuleSet, specs_for
from capcheck.extract.objects import read_objects
from capcheck.extract.passages import read_passages
from capcheck.extract.risks import read_risks
from capcheck.extract.second_printing import confirm_anchor_date, confirm_elsewhere, confirm_timetable
from capcheck.extract.second_reader import confirm_with_second_reader, ruled_tables
from capcheck.extract.two_sets import drop_other_accounts, second_set
from capcheck.extract.verify import OCR_ONLY, FieldResult, comparable, mark_ocr, to_records, verify
from capcheck.llm.background import to_fields, topics_with_material, write_background
from capcheck.llm.gateway import AIUnavailable, Gateway, build_gateway
from capcheck.llm.label_check import ask, downgrade_latest, items_from_map, label_map_for
from capcheck.pdf.model import Page
from capcheck.pdf.ocr import OCREngine, TesseractEngine, tesseract_version
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pdf.sections import SectionMap, locate_sections
from capcheck.pipeline.settle import settle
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
    specs: list[FieldSpec] = field(default_factory=list)  # the specs used, with any table-derived fields
    anchor_tables: list[AnchorTable] = field(default_factory=list)
    pages_read_by_ocr: list[int] = field(default_factory=list)
    ocr_engine: str | None = None
    candidates: dict = field(default_factory=dict, repr=False)  # every reading considered, for error analysis

    def summary(self) -> dict:
        tiers = Counter(r.confidence.value for r in self.results)
        return {
            "fields_version": self.spec_version,
            "pages": self.page_count,
            "seconds": round(self.seconds, 1),
            "sections_found": len(self.sections.sections),
            "sections_unconfirmed": [s.title for s in self.sections.unverified],
            "section_warnings": list(self.sections.warnings),
            "basis_statement_page": self.basis.page if self.basis else None,
            "standalone_periods": sorted(self.basis.standalone_periods) if self.basis else [],
            "all_standalone": bool(self.basis and self.basis.all_standalone),
            "GREEN": tiers.get("GREEN", 0),
            "AMBER": tiers.get("AMBER", 0),
            "RED": tiers.get("RED", 0),
            "pages_needing_ocr": self.pages_needing_ocr,
            "pages_read_by_ocr": self.pages_read_by_ocr,
            "ocr_engine": self.ocr_engine,
            "pages_with_hidden_text_removed": self.hidden_text_pages,
        }


class _FromSettings:
    """Sentinel: analyse_pdf picks the OCR engine from the settings unless one is passed."""


FROM_SETTINGS = _FromSettings()


def default_ocr() -> OCREngine | None:
    """Tesseract on this machine when OCR is on and the executable runs; otherwise None, and a
    scan stays unread (its pages are listed as needing OCR)."""
    s = get_settings()
    if not s.ocr or tesseract_version(s.tesseract_cmd) is None:
        return None
    return TesseractEngine(cmd=s.tesseract_cmd, lang=s.ocr_languages, timeout_s=s.ocr_timeout_s,
                           tessdata_dir=s.tessdata_dir)


def read_pages(data: bytes, ocr: OCREngine | None | _FromSettings = FROM_SETTINGS) -> list[Page]:
    engine = default_ocr() if isinstance(ocr, _FromSettings) else ocr
    with PyMuPDFBackend(data, ocr=engine) as backend:
        return [backend.read_page(i) for i in range(backend.page_count())]


def analyse_pdf(data: bytes, doc_type: str = "rhp", rules: RuleSet | None = None,
                ocr: OCREngine | None | _FromSettings = FROM_SETTINGS) -> Analysis:
    started = time.perf_counter()
    analysis = analyse_pages(read_pages(data, ocr), doc_type, rules, data)
    analysis.seconds = time.perf_counter() - started
    return analysis


def analyse_pages(pages: list[Page], doc_type: str = "rhp", rules: RuleSet | None = None,
                  data: bytes | None = None) -> Analysis:
    """data: the PDF itself, for the independent second reader; without it that reader does not run."""
    started = time.perf_counter()
    version, specs = specs_for(doc_type, rules)
    if doc_type in {"rhp", "drhp"}:
        sections = locate_sections(pages)
        basis = find_basis_statement(pages, sections)
    else:  # short documents (price band advertisement): no contents page, search every page
        sections, basis = SectionMap([], 0, 0), None
    tables_on = page_tables(pages)
    # The statements may be printed a second time, standalone.
    both = basis is not None and bool(basis.other_set)
    group = consolidated_pages(pages, basis) if basis is not None and both else None
    neutral = neutral_pages(pages, basis) if basis is not None and both else frozenset()
    candidates = extract_candidates(pages, sections, specs, tables_anywhere=doc_type == "abridged_prospectus",
                                    tables_on=tables_on, statement_pages=group,
                                    neutral_pages=neutral, alone_periods=basis.standalone_periods if both else ())
    other, covered = second_set(pages, specs, candidates, tables_on) \
        if basis is not None and not both and not basis.all_standalone else (frozenset(), frozenset())
    if basis is not None and other:
        # The statements titled consolidated print other figures than the ones read: two sets, one untitled.
        basis, both = replace(basis, other_set=other, standalone_periods=basis.standalone_periods - covered), True
        candidates = extract_candidates(pages, sections, specs, tables_on=tables_on,
                                        statement_pages=consolidated_pages(pages, basis),
                                        neutral_pages=neutral_pages(pages, basis),
                                        alone_periods=basis.standalone_periods)
    if basis is not None and both:
        candidates = {name: [c for c in found if c.page not in basis.other_set
                             or c.period in basis.standalone_periods] for name, found in candidates.items()}
    candidates = drop_other_accounts(candidates, specs, tables_on)
    tables: list[AnchorTable] = []
    if doc_type == "anchor_letter":  # one field per cell of the allocation table, read from its geometry
        tables = read_anchor_tables(pages)
        row_specs, category_specs, row_candidates = table_candidates(tables)
        specs = [*specs, *row_specs]
        for fid, cands in row_candidates.items():
            candidates.setdefault(fid, []).extend(cands)
    basis_tables = None
    if doc_type in {"rhp", "drhp"}:  # peer comparison, EPS, RoNW and NAV tables in Basis for Offer Price
        basis_tables = read_basis_tables(pages, sections, both_sets=both)
        for name, found in basis_tables.candidates.items():
            candidates[name] = candidates.get(name, []) + found
        specs = [*specs, *basis_tables.specs]
    results = verify(specs, candidates, pages, basis)
    if tables:
        apply_row_checks(results, tables)
        results += category_results(tables)
        specs = [*specs, *category_specs]
    if basis_tables is not None:
        results += basis_tables.text_results
        specs = [*specs, *basis_tables.text_specs]
        finish_basis(results, basis_tables)
    if doc_type in {"rhp", "drhp"}:
        confirm_elsewhere(results, specs, pages, tables_on)
        confirm_timetable(results)
        confirm_anchor_date(results, pages)
        if data is not None:
            confirm_with_second_reader(results, specs, basis_tables, ruled_tables(data))
    if doc_type in {"rhp", "drhp"}:  # verbatim prose and people for the IC note
        prose = read_passages(pages, sections)
        results += prose.results
        specs = [*specs, *prose.specs]
        # A director's number printed again beside the same name, where the table wraps the name.
        numbers = [r for r in prose.results if r.field.startswith("director_") and r.field.endswith("_din")]
        names = [r for r in prose.results if r.field.startswith("director_") and r.field.endswith("_name")
                 and r.confidence is Confidence.GREEN]
        confirm_elsewhere([*names, *numbers], prose.specs, pages, tables_on)
        for listed in (read_risks(pages, sections), read_objects(pages, sections)):  # numbered lists, as printed
            results += listed.results
            specs = [*specs, *listed.specs]
    mark_ocr(results, pages)  # after every check: a value read by OCR is held at AMBER
    scanned = [p.number for p in pages if p.ocr]
    return Analysis(
        page_count=len(pages), sections=sections, basis=basis, results=results, spec_version=version,
        seconds=time.perf_counter() - started,
        pages_needing_ocr=[p.number for p in pages if p.needs_ocr],
        hidden_text_pages=[p.number for p in pages if p.hidden],
        specs=list(specs), anchor_tables=tables,
        pages_read_by_ocr=scanned, ocr_engine=next((p.ocr_engine for p in pages if p.ocr), None),
        candidates=candidates,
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


def _same_value(a: ExtractedField, b: ExtractedField) -> bool:
    if isinstance(a.value, str) or isinstance(b.value, str):
        return text_key(str(a.value)) == text_key(str(b.value))
    ua, ub = (Unit(a.unit) if a.unit else None), (Unit(b.unit) if b.unit else None)
    return comparable(a.value, ua) == comparable(b.value, ub)


def cross_check_documents(repo, ipo_id: UUID, records: list[ExtractedField]) -> list[ExtractedField]:
    """A field another document already states is a second source. The same value confirms the
    new reading (a single-location AMBER becomes GREEN); a different value is a conflict: the
    field is left blank and sent to the conflict register until a person resolves it. A conflict
    keeps every source's reading, ranked (exchange first, aggregators last), so the register can
    suggest one; a third document joins the conflict rather than replacing it. A snapshot that
    changes while the issue is open (NSE bid details) is replaced by the next one read. A value a
    person confirmed or corrected is never replaced by a later document: one that disagrees
    reopens it as a conflict."""
    latest = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    docs: dict[UUID, object | None] = {}

    def doc(document_id: UUID):
        if document_id not in docs:
            try:
                docs[document_id] = repo.get_document(document_id)
            except Exception:  # noqa: BLE001 - an unknown document is simply not a second source
                docs[document_id] = None
        return docs[document_id]

    def digest(document_id: UUID) -> str | None:
        d = doc(document_id)
        return d.sha256 if d else None

    def reading(f: ExtractedField) -> SourceReading:
        d = doc(f.source.document_id)
        r, authority = source_rank(d.doc_type if d else "")
        if read_by_ocr(f):  # a scan's reading ranks below any text layer, whatever the document
            r, authority = max(r, OCR_RANK), f"{authority}, read by OCR"
        if reviewed_by_person(f):
            how = "corrected" if f.status is ValidationStatus.CORRECTED else "confirmed"
            authority = f"{authority}, {how} by {f.created_by}"
        return SourceReading(value=f.value, unit=f.unit, source=f.source, doc_type=d.doc_type if d else "unknown",
                             rank=r, authority=authority)

    out = []
    for r in records:
        prev = latest.get((r.field, r.period))
        open_conflict = (prev is not None and prev.status is ValidationStatus.CONFLICT and prev.readings
                         and not reviewed_by_person(prev))
        if open_conflict and r.value is not None and r.source is not None:
            same_file = {digest(x.source.document_id) for x in prev.readings}
            if digest(r.source.document_id) in same_file:
                kept = [x for x in prev.readings if digest(x.source.document_id) != digest(r.source.document_id)]
            else:
                kept = list(prev.readings)
            readings = ordered([*kept, reading(r)])
            out.append(_conflict(r, readings))
            continue
        if (r.value is None or r.source is None or prev is None or prev.value is None
                or (prev.source is not None and (prev.source.document_id == r.source.document_id
                                                 or digest(prev.source.document_id) == digest(r.source.document_id)))):
            out.append(r)  # the same file uploaded twice is not a second source
            continue
        if reviewed_by_person(prev):
            # A person's decision is never replaced by a later document. Agreeing adds nothing;
            # disagreeing reopens the field as a conflict, with the person's value as one reading.
            if prev.source is not None and not _same_value(r, prev):
                out.append(_conflict(r, ordered([reading(prev), reading(r)])))
            continue
        if prev.source is None:
            out.append(r)
            continue
        where = f"{prev.source.file_name} p{prev.source.page}"
        if _snapshot(doc(prev.source.document_id)) and _snapshot(doc(r.source.document_id)):
            # Bid details change through the day: a later snapshot replaces the earlier one.
            out.append(r.model_copy(update={
                "checks_passed": (*r.checks_passed, f"snapshot: replaces the earlier bid details in {where}")}))
            continue
        if _same_value(r, prev):
            if _market_data(doc(r.source.document_id)) and not read_by_ocr(r):
                continue  # a market data site agreeing adds nothing: the field keeps the better source's citation
            confirmed = _confirmed(r, prev, where)
            if prev.confidence is Confidence.GREEN and confirmed.confidence is not Confidence.GREEN:
                continue  # agreeing with a verified value must not replace it with one still to review
            out.append(confirmed)
        else:
            out.append(_conflict(r, ordered([reading(prev), reading(r)])))
    return out


def read_by_ocr(f: ExtractedField) -> bool:
    return "ocr" in f.extractors


def _confirmed(r: ExtractedField, prev: ExtractedField, where: str) -> ExtractedField:
    """The other document prints the same value. A single printing becomes GREEN. An OCR reading
    becomes GREEN only when the agreeing document has a text layer: two scans that agree are
    noted, and still wait for a person."""
    single = "agreement: single location only"
    if read_by_ocr(r) and read_by_ocr(prev):
        return r.model_copy(update={"checks_passed": (*r.checks_passed, f"agreement: matches {where} (also OCR)")})
    lifted = {single, OCR_ONLY} if read_by_ocr(r) else {single}
    if not any(c.startswith("basis:") for c in prev.checks_failed):
        # The other document states the basis (consolidated or standalone) and prints the same figure.
        lifted |= {c for c in r.checks_failed if c.startswith("basis: consolidated/standalone basis not stated")}
    note = f"agreement: matches {where}" + (" (text layer)" if read_by_ocr(r) else "")
    failed = tuple(c for c in r.checks_failed if c not in lifted)
    changes: dict = {"checks_passed": (*r.checks_passed, note), "checks_failed": failed}
    if r.confidence is Confidence.AMBER and not failed and r.checks_failed:
        changes.update(confidence=Confidence.GREEN, status=ValidationStatus.VERIFIED)
    return r.model_copy(update=changes)


SNAPSHOT_TYPES = {"nse_bid_details"}  # documents whose figures change while the issue is open
SUPPORTING_TYPES = {"abridged_prospectus"}  # summaries of the RHP: read as a second source only


def _market_data(d) -> bool:
    """A market data site ranks below every filing: it can disagree (and go to the register) but
    never confirms a value or becomes its citation."""
    return d is not None and source_rank(d.doc_type)[0] >= MARKET_DATA_RANK


MARKET_DATA_RANK = 4


def _snapshot(d) -> bool:
    return d is not None and d.doc_type in SNAPSHOT_TYPES


def _conflict(r: ExtractedField, readings: tuple[SourceReading, ...]) -> ExtractedField:
    detail = "; ".join(f"{x.source.file_name} p{x.source.page}: {x.value} {x.unit or ''}".rstrip()
                       for x in readings)
    failed = tuple(c for c in r.checks_failed if not c.startswith("agreement: sources disagree"))
    return r.model_copy(update={
        "value": None, "confidence": Confidence.RED, "status": ValidationStatus.CONFLICT, "readings": readings,
        "checks_failed": (*failed, f"agreement: sources disagree ({detail})"),
        "note": suggestion_text(readings)})


def respect_reviews(repo, ipo_id: UUID, records: list[ExtractedField]) -> list[ExtractedField]:
    """A value a person reviewed is not replaced silently by a later machine reading. The same
    value adds nothing; a different value is stored for review (AMBER), naming who confirmed what.
    A conflict with another document (cross_check_documents) passes as it is."""
    latest = {(f.field, f.period): f for f in repo.latest_fields(ipo_id)}
    out = []
    for r in records:
        prev = latest.get((r.field, r.period))
        if prev is None or not reviewed_by_person(prev) or r.status is ValidationStatus.CONFLICT:
            out.append(r)  # a conflict already carries the person's value as one of its readings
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
        specs = analysis.specs or specs
        records = to_records(analysis.results, specs, doc.ipo_id, doc.id, doc.file_name)
        if doc.doc_type in SUPPORTING_TYPES:
            # A summary of the RHP is a second source, not a checklist: what it leaves out is not
            # "missing" (the RHP's own reading says that), so only what it prints is stored.
            records = [r for r in records if r.status is not ValidationStatus.MISSING]
        records = keep_stated_values(repo, doc.ipo_id, records)
        records = respect_reviews(repo, doc.ipo_id, cross_check_documents(repo, doc.ipo_id, records))
        records = settle(repo, doc.ipo_id, records)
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
    printed for the note to use.

    The passages come only from this job's own document, so the model is called under that
    document's classification and nothing else: a confidential DRHP read earlier never rides along
    with a public RHP read later."""
    job = repo.get_job(job_id)
    doc = repo.get_document(job.document_id)
    background = (job.summary or {}).get("ai_background") or {}
    if background.get("status") != "queued":
        return
    if gateway is None:
        background = {"status": "skipped", "reason": "AI background text switched off"}
    else:
        try:
            own = [f for f in repo.latest_fields(doc.ipo_id) if f.source is not None and f.source.document_id == doc.id]
            drafts, skipped = write_background(gateway, own, ipo_id=doc.ipo_id,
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
