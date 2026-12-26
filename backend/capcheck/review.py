"""Maker-checker rules, kept apart from the API so they can be tested on their own.

A maker reviews the fields extraction could not settle (AMBER and RED), accepting or
correcting each with a reason, and records the analyst inputs. Submitting freezes a snapshot:
the exact field versions and inputs version, hashed. Critical values still open stop a plain
submission; the maker may send them as they are by choosing to and giving a reason, and the
checker must then give a reason to approve. An open value stays open: it is never marked
verified by being submitted. A checker who took no part in preparing
the snapshot approves it or returns it with a reason. If any field or input changes later, the
hash no longer matches and the approval is reported as stale; outputs then say so.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from capcheck.audit.chain import canonical_json
from capcheck.domain.records import Confidence, Criticality, ExtractedField, ValidationStatus, utcnow
from capcheck.store.repo import AnalystInputsRecord, DecisionRecord, SubmissionRecord

SYSTEM = "system"
MIN_REASON = 10  # characters


class ReviewError(ValueError):
    """A request that breaks a review rule. `status` is the HTTP status the API returns."""

    def __init__(self, message: str, status: int = 409, details: list | None = None):
        super().__init__(message)
        self.status, self.details = status, details or []


def reviewed_by_person(f: ExtractedField) -> bool:
    """Machine readings ("system") and model drafts ("ai:<model>") are not a person's review."""
    return f.created_by != SYSTEM and not f.created_by.startswith("ai:")


def not_stated(f: ExtractedField) -> bool:
    """The document itself prints NA or [●] for a value that is not critical: read, cited, and
    nothing for a person to settle. The value stays blank and is never used."""
    return (f.status is ValidationStatus.MISSING and f.source is not None
            and f.criticality is not Criticality.CRITICAL)


def open_items(fields: Iterable[ExtractedField]) -> list[ExtractedField]:
    """Fields a person still has to look at: not yet reviewed, and not settled by the checks."""
    return [f for f in fields if not reviewed_by_person(f) and f.confidence in (Confidence.AMBER, Confidence.RED)
            and not not_stated(f)]


def open_critical(fields: Iterable[ExtractedField]) -> list[ExtractedField]:
    return [f for f in open_items(fields) if f.criticality is Criticality.CRITICAL]


def _field_labels(fields: Iterable[ExtractedField]) -> list[str]:
    return [f.field + (f" ({f.period})" if f.period else "") for f in fields]


TEXT_UNITS = ("text",)
DATE_UNITS = ("date",)
MAX_TEXT = 500


def corrected_value(unit: str | None, value: Decimal | str | None) -> Decimal | str:
    """The corrected value in the field's own kind: text stays text, a date is an ISO date
    (stored as text, as extraction stores it), anything else must be a number. Never guesses:
    a value of the wrong kind is refused, not converted."""
    if value is None:
        raise ReviewError("a correction needs the value", 422)
    if unit in TEXT_UNITS:
        text = str(value).strip()
        if not text:
            raise ReviewError("a correction needs the text as the document states it", 422)
        if len(text) > MAX_TEXT:
            raise ReviewError(f"the text is longer than {MAX_TEXT} characters", 422)
        return text
    if unit in DATE_UNITS:
        text = str(value).strip()
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise ReviewError("a date is corrected as YYYY-MM-DD, as the document states it", 422) from exc
        if parsed.isoformat() != text:
            raise ReviewError("a date is corrected as YYYY-MM-DD, as the document states it", 422)
        return text
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise ReviewError("this field holds a number; correct it with the figure the document states", 422) from exc


MAX_BATCH = 60


def batchable(f: ExtractedField) -> bool:
    """Values one look at the page settles together: read once, nothing else wrong with them."""
    return (f.value is not None and f.source is not None and f.confidence is Confidence.AMBER
            and not reviewed_by_person(f) and not f.created_by.startswith("ai:")
            and all(c == "agreement: single location only" for c in f.checks_failed))


def not_found(f: ExtractedField) -> bool:
    """A value that is not critical and that the reader found nowhere in the document. Many of these
    a document simply does not print (an employee trust it does not have), so one look at the list
    settles them together. A critical value is never in this list."""
    return (f.value is None and f.source is None and f.criticality is not Criticality.CRITICAL
            and not f.readings and not reviewed_by_person(f)
            and all(c == "no candidate found" for c in f.checks_failed))


def _confirm_absent(latest: Sequence[ExtractedField], user: str, versions: Sequence[int]) -> list[ExtractedField]:
    out = []
    for f, v in zip(latest, versions, strict=True):
        if f.version != v:
            raise ReviewError(f"{f.field} changed (now version {f.version}); reload and review again")
        out.append(f.model_copy(update={
            "id": uuid4(), "created_at": utcnow(), "created_by": user, "status": ValidationStatus.MISSING,
            "checks_passed": (*f.checks_passed, f"confirmed by {user}: not printed in the document"),
            "reason": "looked for, and the document does not print it", "note": "Not printed in the document."}))
    return out


def review_batch(latest: Sequence[ExtractedField], *, user: str, versions: Sequence[int]) -> list[ExtractedField]:
    """One decision over values printed on the same page. Each keeps its own version, page and
    reason. One that changed, or that needs a decision of its own, stops the whole batch."""
    if not latest:
        raise ReviewError("choose at least one value", 422)
    if len(latest) > MAX_BATCH:
        raise ReviewError(f"at most {MAX_BATCH} values at a time", 422)
    if all(not_found(f) for f in latest):
        return _confirm_absent(latest, user, versions)
    if len({(f.source.document_id, f.source.page) if f.source else None for f in latest}) != 1:
        raise ReviewError("only values printed on the same page are confirmed together", 422)
    if alone := [f for f in latest if not batchable(f)]:
        raise ReviewError(f"{', '.join(_field_labels(alone))}: needs a decision of its own", 422)
    reason = f"confirmed against the document, with the {len(latest)} values on this page" if len(latest) > 1 else None
    return [review_field(f, user=user, action="accept", expected_version=v, value=None, reason=reason)
            for f, v in zip(latest, versions, strict=True)]


def review_field(latest: ExtractedField, *, user: str, action: str, expected_version: int,
                 value: Decimal | str | None, reason: str | None, reading: int | None = None) -> ExtractedField:
    """A new version of the field recording the person's decision. Never edits the old one."""
    if latest.version != expected_version:
        raise ReviewError(f"this field changed (now version {latest.version}); reload and review again")
    reason = (reason or "").strip() or None
    if action == "accept":
        if latest.value is None:
            raise ReviewError("there is no value to accept; correct it with the value the document states", 422)
        if latest.created_by == user and latest.status is ValidationStatus.VERIFIED:
            # A second press of Accept (or a held key) would add a version that records nothing new.
            raise ReviewError(f"you already confirmed this value (version {latest.version})")
        page = f" on page {latest.source.page}" if latest.source else ""
        earlier = tuple(c for c in latest.checks_passed if not c.startswith("confirmed by "))
        return latest.model_copy(update={
            "id": uuid4(), "created_at": utcnow(), "created_by": user, "status": ValidationStatus.VERIFIED,
            "checks_passed": (*earlier, f"confirmed by {user} against the document{page}"),
            "reason": reason or "confirmed against the document",
        })
    if action == "correct":
        value = corrected_value(latest.unit, value)
        if not reason or len(reason) < 10:
            raise ReviewError("a correction needs a reason of at least 10 characters", 422)
        return latest.model_copy(update={
            "id": uuid4(), "created_at": utcnow(), "created_by": user, "value": value,
            "status": ValidationStatus.CORRECTED, "reason": reason,
            "note": f"corrected by {user}; was {latest.value if latest.value is not None else '[blank]'}",
        })
    if action == "resolve":
        # A conflict settled by choosing one source's reading. The suggestion (exchange first) is
        # only a suggestion: the person picks, gives the reason, and the other readings stay on record.
        if latest.status is not ValidationStatus.CONFLICT or not latest.readings:
            raise ReviewError("only a conflict between sources is resolved by choosing a source", 422)
        if reading is None or not 0 <= reading < len(latest.readings):
            raise ReviewError("choose one of the sources", 422)
        if not reason or len(reason) < 10:
            raise ReviewError("resolving a conflict needs a reason of at least 10 characters", 422)
        chosen = latest.readings[reading]
        others = "; ".join(f"{x.source.file_name} p{x.source.page}: {x.value}" for i, x in enumerate(latest.readings)
                           if i != reading)
        return latest.model_copy(update={
            "id": uuid4(), "created_at": utcnow(), "created_by": user, "value": chosen.value, "unit": chosen.unit,
            "source": chosen.source, "status": ValidationStatus.VERIFIED, "reason": reason,
            "checks_passed": (*latest.checks_passed, f"conflict resolved by {user}: chose {chosen.source.file_name} "
                                                     f"p{chosen.source.page} ({chosen.authority})"),
            "note": f"resolved by {user}; set aside {others}",
        })
    raise ReviewError(f"unknown review action {action!r}", 422)


def snapshot(fields: Sequence[ExtractedField], inputs: AnalystInputsRecord | None,
             policy_version: str) -> tuple[dict, str]:
    body = {
        "fields": sorted([[f.field, f.period or "", str(f.id), f.version] for f in fields]),
        "inputs": [str(inputs.id), inputs.version] if inputs else None,
        "policy_version": policy_version,
    }
    return body, hashlib.sha256(canonical_json(body)).hexdigest()


def preparers(fields: Iterable[ExtractedField], inputs: AnalystInputsRecord | None, submitter: str) -> tuple[str, ...]:
    """Everyone whose work is in the snapshot. None of them may approve it."""
    people = {submitter, *(f.created_by for f in fields if reviewed_by_person(f))}
    if inputs:
        people.add(inputs.created_by)
    return tuple(sorted(people))


def make_submission(ipo_id, fields: Sequence[ExtractedField], inputs: AnalystInputsRecord | None,
                    policy_version: str, user: str, note: str | None, *,
                    with_open_items: bool = False) -> SubmissionRecord:
    if not fields:
        raise ReviewError("there is nothing to submit; extract a document first")
    note = (note or "").strip() or None
    blocking = open_critical(fields)
    if blocking and with_open_items:
        if not note or len(note) < MIN_REASON:
            raise ReviewError(f"submitting with critical values still open needs a reason of at least {MIN_REASON} "
                              "characters", 422)
    elif blocking:
        raise ReviewError(f"{len(blocking)} critical field(s) still need review", 409,
                          [{"field": f.field, "period": f.period, "confidence": f.confidence.value,
                            "why": list(f.checks_failed)} for f in blocking])
    body, digest = snapshot(fields, inputs, policy_version)
    return SubmissionRecord(ipo_id=ipo_id, submitted_by=user, snapshot=body, snapshot_sha256=digest,
                            preparers=preparers(fields, inputs, user), note=note)


def decide(submission: SubmissionRecord, latest: SubmissionRecord | None, existing: DecisionRecord | None,
           current_sha256: str, *, checker: str, decision: str, reason: str | None,
           critical_open: Sequence[ExtractedField] = ()) -> DecisionRecord:
    """`critical_open`: critical values nobody has settled in this snapshot. The hash check below
    proves the evidence has not changed, so the current open values are the submitted ones."""
    if latest is None or latest.id != submission.id:
        raise ReviewError("a newer submission exists for this IPO; decide on that one")
    if existing is not None:
        raise ReviewError(f"this submission was already {existing.decision} by {existing.checker_id}")
    if checker in submission.preparers:
        raise ReviewError("you prepared part of this submission; another checker must decide", 403)
    if current_sha256 != submission.snapshot_sha256:
        raise ReviewError("the evidence changed after submission; the maker must submit again")
    reason = (reason or "").strip() or None
    if decision == "rejected" and (not reason or len(reason) < 10):
        raise ReviewError("returning a submission needs a reason of at least 10 characters", 422)
    if decision == "approved" and critical_open and (not reason or len(reason) < MIN_REASON):
        raise ReviewError(f"{len(critical_open)} critical value(s) are still open; approving needs a reason of at "
                          f"least {MIN_REASON} characters", 422, [{"field": x} for x in _field_labels(critical_open)])
    if decision not in ("approved", "rejected"):
        raise ReviewError(f"unknown decision {decision!r}", 422)
    return DecisionRecord(submission_id=submission.id, ipo_id=submission.ipo_id, maker_id=submission.submitted_by,
                          checker_id=checker, decision=decision, reason=reason)


@dataclass(frozen=True)
class ApprovalState:
    state: str  # draft | submitted | approved | returned | stale
    current_sha256: str
    submission: SubmissionRecord | None
    decision: DecisionRecord | None
    open_items: list[ExtractedField]

    @property
    def open_critical(self) -> list[ExtractedField]:
        return open_critical(self.open_items)

    @property
    def _open_note(self) -> str:
        n = len(self.open_critical)
        return f" with {n} critical value{'' if n == 1 else 's'} still open" if n else ""

    @property
    def label(self) -> str:
        if self.state == "approved" and self.decision:
            return (f"Approved by {self.decision.checker_id} on {self.decision.created_at:%Y-%m-%d %H:%M} UTC"
                    f"{self._open_note} (snapshot {self.current_sha256[:12]})")
        return {"draft": "Draft: not submitted for approval",
                "submitted": f"Submitted{self._open_note}: awaiting checker",
                "returned": "Returned to maker", "stale": "Draft: evidence changed after approval"}.get(
                    self.state, self.state)


def approval_state(fields: Sequence[ExtractedField], inputs: AnalystInputsRecord | None, policy_version: str,
                   submission: SubmissionRecord | None, decision: DecisionRecord | None) -> ApprovalState:
    _, digest = snapshot(fields, inputs, policy_version)
    items = open_items(fields)
    if submission is None:
        state = "draft"
    elif submission.snapshot_sha256 != digest:
        state = "stale"
    elif decision is None:
        state = "submitted"
    else:
        state = "approved" if decision.decision == "approved" else "returned"
    return ApprovalState(state, digest, submission, decision, items)
