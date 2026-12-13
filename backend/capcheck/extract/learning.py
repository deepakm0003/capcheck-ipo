"""Learning from corrections, under the bank's control.

When a maker corrects a value and points at the page that prints it, CapCheck reads that page,
finds the table row holding the value and, if the row's name is new for that field, proposes it
as another name for the field. A checker who did not propose it approves or rejects it. Approved
names join the field specification at the next extraction, as a new rule-set version that every
extraction records, and a checker can withdraw one later.

Nothing is trained on bank data and no model weights change. Each learned rule is a row name a
person can read, with the page it came from and who approved it. Rule sets are stored as files:
each version is kept, and its SHA-256 goes into the audit log.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from capcheck.domain.numbers import MONEY_UNITS, Unit, convert
from capcheck.extract.candidates import SPEC_FILES, FieldSpec, clean_label, load_specs
from capcheck.ingest.storage import ObjectStore
from capcheck.pdf.model import Page
from capcheck.pdf.tables import read_table

CURRENT_KEY = "learning/rules.json"
Status = Literal["proposed", "approved", "rejected", "withdrawn"]
_LETTERS = re.compile(r"[a-z]")


class Example(BaseModel):
    ipo_id: UUID
    document_id: UUID
    file_name: str
    page: int
    period: str | None
    printed: str
    quote: str


class LearnedRule(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    spec: str  # the field specification file it extends, e.g. fields_v1.yaml
    field: str
    label: str  # the row name as cleaned for matching, lower case
    status: Status = "proposed"
    proposed_by: str
    proposed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    example: Example
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None


class RuleSet(BaseModel):
    version: int = 0
    rules: list[LearnedRule] = []

    def approved(self, spec: str | None = None) -> list[LearnedRule]:
        return [r for r in self.rules if r.status == "approved" and (spec is None or r.spec == spec)]

    def get(self, rule_id: UUID) -> LearnedRule:
        for r in self.rules:
            if r.id == rule_id:
                return r
        raise KeyError(str(rule_id))


class LearningError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


# --- storage ------------------------------------------------------------------------------


def _missing(exc: Exception) -> bool:
    return isinstance(exc, FileNotFoundError) or type(exc).__name__ == "NoSuchKey"


class RuleBook:
    """Rule sets in object storage: the current one, and every earlier version kept unchanged."""

    def __init__(self, store: ObjectStore):
        self.store = store

    def load(self) -> RuleSet:
        try:
            return RuleSet.model_validate_json(self.store.get(CURRENT_KEY))
        except Exception as exc:
            if _missing(exc):
                return RuleSet()
            raise

    def save(self, rules: RuleSet, expected_version: int) -> tuple[RuleSet, str]:
        """Write the next version. expected_version stops two people overwriting each other."""
        if self.load().version != expected_version:
            raise LearningError("the rules changed since you loaded them: reload and try again")
        new = RuleSet(version=expected_version + 1, rules=rules.rules)
        data = json.dumps(new.model_dump(mode="json"), indent=1, sort_keys=True).encode()
        self.store.put(f"learning/rules_v{new.version}.json", data)
        self.store.put(CURRENT_KEY, data)
        return new, hashlib.sha256(data).hexdigest()


# --- applying rules to the field specification ----------------------------------------------


def spec_file(doc_type: str) -> str:
    if doc_type not in SPEC_FILES:
        raise LearningError(f"no field specification for document type {doc_type!r}", 422)
    return SPEC_FILES[doc_type]


def extra_labels(rules: Iterable[LearnedRule], spec: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in rules:
        if r.status == "approved" and r.spec == spec:
            out.setdefault(r.field, []).append(re.escape(r.label))
    return out


# --- finding the row behind a corrected value -------------------------------------------------


class Found(BaseModel):
    label: str
    period: str | None
    printed: str
    quote: str


def _same(printed: Decimal, table_unit: Unit | None, value: Decimal, field_unit: str | None) -> bool:
    if printed == value:
        return True
    try:
        unit = Unit(field_unit) if field_unit else None
    except ValueError:
        return False
    if table_unit in MONEY_UNITS and unit in MONEY_UNITS:
        return convert(printed, table_unit, unit) == value
    return False


def find_rows(page: Page, value: Decimal, unit: str | None, period: str | None) -> list[Found]:
    """Rows on the page that print this value, in the period's column when the column has one."""
    table = read_table(page) or read_table(page, min_value_columns=1)
    if table is None:
        return []
    out = []
    for row in table.rows:
        for cell in row.cells:
            if not isinstance(cell.value, Decimal) or not _same(cell.value, table.unit, value, unit):
                continue
            col = table.columns[cell.column].period if cell.column < len(table.columns) else None
            if period and col and col != period:
                continue
            out.append(Found(label=clean_label(row.label).lower(), period=col, printed=cell.text,
                             quote=row.text[:500]))
    return out


def check_label(label: str, field: str, specs: Sequence[FieldSpec], book: RuleSet, spec: str) -> None:
    """Refuse names that would teach the extractor something wrong or useless."""
    if len(_LETTERS.findall(label)) < 4 or len(label) > 120:
        raise LearningError(f"the row name {label!r} is too short or too long to be a reliable rule", 422)
    target = next((s for s in specs if s.id == field), None)
    if target is None or target.label is None:
        raise LearningError("only values read from table rows can be learned", 422)
    if target.label.match(label):
        raise LearningError(f"CapCheck already reads rows named {label!r} for this field: the value was "
                            "missed for another reason, so no new rule would help", 409)
    for other in specs:  # one row name must never mean two fields
        if other.id != field and other.label is not None and other.label.match(label):
            raise LearningError(f"rows named {label!r} already belong to {other.id}", 409)
    for r in book.rules:
        if r.spec == spec and r.label == label and r.status in {"proposed", "approved"}:
            raise LearningError(f"this row name is already {r.status} for {r.field}", 409)


def propose(*, field: str, label: str, spec: str, specs: Sequence[FieldSpec], book: RuleSet, user: str,
            example: Example) -> LearnedRule:
    check_label(label, field, specs, book, spec)
    return LearnedRule(spec=spec, field=field, label=label, proposed_by=user, example=example)


def decide(book: RuleSet, rule_id: UUID, *, user: str, decision: str, reason: str | None) -> RuleSet:
    """Maker-checker: a checker who did not propose the rule approves, rejects or withdraws it."""
    try:
        rule = book.get(rule_id)
    except KeyError as exc:
        raise LearningError("no such rule", 404) from exc
    if rule.proposed_by == user:
        raise LearningError("the person who proposed a rule cannot decide on it", 403)
    allowed = {"approve": ("proposed", "approved"), "reject": ("proposed", "rejected"),
               "withdraw": ("approved", "withdrawn")}
    before, after = allowed[decision]
    if rule.status != before:
        raise LearningError(f"the rule is {rule.status}, so it cannot be {decision}d", 409)
    if decision != "approve" and not (reason and len(reason.strip()) >= 10):
        raise LearningError("give a reason of at least 10 characters", 422)
    updated = rule.model_copy(update={"status": after, "decided_by": user, "decided_at": datetime.now(UTC),
                                      "reason": reason})
    return RuleSet(version=book.version, rules=[updated if r.id == rule_id else r for r in book.rules])


def specs_for(doc_type: str, rules: RuleSet | None) -> tuple[str, list[FieldSpec]]:
    """The field specification for a document type, widened by the approved learned rules."""
    extra = extra_labels(rules.rules, spec_file(doc_type)) if rules else {}
    return load_specs(doc_type, extra_labels=extra, learned_version=rules.version if extra and rules else None)
