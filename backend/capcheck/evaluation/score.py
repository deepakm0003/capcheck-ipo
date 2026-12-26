"""Score extracted fields against a hand-built answer key.

The most important number is silent errors: a GREEN value that is wrong. GREEN values flow
into calculations without a person looking at them, so this must be zero. A wrong value
that was marked AMBER or RED was caught by the checks and sent to a person.

Run on real documents:
    python -m capcheck.evaluation.score --doc RHP.pdf:rhp:eval/answer_keys/tonbo_rhp.yaml \\
        --doc AD.pdf:price_band_ad:eval/answer_keys/tonbo_price_band_ad.yaml --out report.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

import yaml

from capcheck.domain.numbers import Unit, convert
from capcheck.domain.records import Confidence, ExtractedField, ValidationStatus
from capcheck.extract.verify import _name_key

PLACEHOLDER = "[●]"
_DOC_SPEC = re.compile(r"^(?P<pdf>(?:[A-Za-z]:)?[^:]+):(?P<doc_type>[a-z_]+):(?P<key>(?:[A-Za-z]:)?[^:]+)$")
_MONEY = {u.value for u in (Unit.RUPEE, Unit.THOUSAND, Unit.LAKH, Unit.MILLION, Unit.CRORE, Unit.BILLION)}


class Outcome(StrEnum):
    CORRECT_GREEN = "correct, GREEN"  # used automatically, and right
    CORRECT_REVIEW = "correct, sent to review"  # AMBER, or confirmed by a person
    WRONG_GREEN = "WRONG, GREEN"  # silent error: would be used without review
    WRONG_REVIEW = "wrong, sent to review"  # caught by the checks
    WITHHELD = "withheld (RED)"  # no value given: safe, but a person must fill it
    PLACEHOLDER_OK = "[●] recognised"
    PLACEHOLDER_MISSED = "[●] not recognised"
    NOT_EXTRACTED = "not extracted"


@dataclass(frozen=True)
class KeyValue:
    field: str
    period: str | None
    unit: str
    value: Decimal | str | None  # None when the document prints [●]; a str for a date or a name
    page: int

    @property
    def placeholder(self) -> bool:
        return self.value is None


@dataclass(frozen=True)
class AnswerKey:
    document: str
    doc_type: str
    sha256: str
    basis: dict[str, str]
    values: list[KeyValue]
    spot_checked_by: str | None
    role: str = "development"  # development | held_out


def load_key(path: str | Path) -> AnswerKey:
    raw = yaml.safe_load(Path(path).read_text("utf-8"))
    values = []
    for entry in raw["fields"]:
        items = entry["values"].items() if "values" in entry else [(None, entry["value"])]
        for period, printed in items:
            if printed == PLACEHOLDER:
                value = None
            elif entry["unit"] in {"date", "text"}:
                value = str(printed)  # ISO date or a name as printed
            else:
                value = Decimal(printed)
            values.append(KeyValue(entry["field"], period, entry["unit"], value, entry["page"]))
    keys = [(v.field, v.period) for v in values]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path}: duplicate field and period in the answer key")
    role = raw.get("role", "development")
    if role not in {"development", "held_out"}:
        raise ValueError(f"{path}: role must be development or held_out")
    return AnswerKey(raw["document"], raw["doc_type"], raw["sha256"], raw.get("basis", {}), values,
                     raw.get("spot_checked_by"), role)


def _same(key: KeyValue, got: ExtractedField) -> bool:
    if isinstance(key.value, str) or isinstance(got.value, str):
        # A name is the same in capitals and by an exchange's short name ("BSE" for "BSE Limited").
        return _name_key(str(key.value)) == _name_key(str(got.value))
    value = Decimal(got.value)
    if key.unit in _MONEY and got.unit in _MONEY:
        return convert(key.value, Unit(key.unit), Unit.RUPEE) == convert(value, Unit(got.unit), Unit.RUPEE)
    return key.value == value


def judge(key: KeyValue, got: ExtractedField | None) -> Outcome:
    if got is None:
        return Outcome.NOT_EXTRACTED
    trusted = got.confidence is Confidence.GREEN or got.created_by != "system"
    if key.placeholder:
        if got.status is ValidationStatus.MISSING:
            return Outcome.PLACEHOLDER_OK
        # The document prints [●]: a figure that would be used without review was invented.
        return Outcome.WRONG_GREEN if got.value is not None and trusted else Outcome.PLACEHOLDER_MISSED
    if got.value is None:
        return Outcome.WITHHELD
    if _same(key, got):
        return Outcome.CORRECT_GREEN if got.confidence is Confidence.GREEN else Outcome.CORRECT_REVIEW
    return Outcome.WRONG_GREEN if trusted else Outcome.WRONG_REVIEW


@dataclass
class Row:
    field: str
    period: str | None
    expected: str
    got: str
    confidence: str
    outcome: str
    key_page: int
    cited_page: int | None
    basis_ok: bool | None
    detail: str = ""


@dataclass
class Score:
    document: str
    role: str
    spot_checked_by: str | None
    total: int
    counts: dict[str, int]
    silent_errors: int
    green_precision: float | None  # correct GREEN / all GREEN with a value
    auto_coverage: float  # correct GREEN / values the document discloses
    caught_or_correct: float  # share of disclosed values that are right or sent to a person
    basis_mismatches: int
    rows: list[Row] = field(default_factory=list)
    extra_fields: list[str] = field(default_factory=list)
    seconds: float | None = None


def score(key: AnswerKey, fields: Sequence[ExtractedField], seconds: float | None = None) -> Score:
    by_key = {(f.field, f.period): f for f in fields}
    rows, outcomes = [], Counter()
    basis_mismatches = 0
    for kv in key.values:
        got = by_key.get((kv.field, kv.period))
        outcome = judge(kv, got)
        outcomes[outcome] += 1
        expected_basis = key.basis.get(kv.period or "")
        basis_ok = None if not expected_basis or got is None or got.basis.value == "n/a" else (
            got.basis.value == expected_basis)
        basis_mismatches += basis_ok is False
        rows.append(Row(
            field=kv.field, period=kv.period, expected=PLACEHOLDER if kv.placeholder else str(kv.value),
            got="-" if got is None else (PLACEHOLDER if got.status is ValidationStatus.MISSING else str(got.value)),
            confidence="-" if got is None else got.confidence.value, outcome=outcome.value, key_page=kv.page,
            cited_page=got.source.page if got is not None and got.source else None, basis_ok=basis_ok,
            detail="" if got is None else "; ".join(got.checks_failed)))
    disclosed = sum(1 for kv in key.values if not kv.placeholder)
    green = outcomes[Outcome.CORRECT_GREEN] + outcomes[Outcome.WRONG_GREEN]
    in_key = {(kv.field, kv.period) for kv in key.values}
    return Score(
        document=key.document, role=key.role, spot_checked_by=key.spot_checked_by, total=len(key.values),
        counts={o.value: outcomes[o] for o in Outcome},
        silent_errors=outcomes[Outcome.WRONG_GREEN],
        green_precision=outcomes[Outcome.CORRECT_GREEN] / green if green else None,
        auto_coverage=outcomes[Outcome.CORRECT_GREEN] / disclosed if disclosed else 0.0,
        caught_or_correct=(disclosed - outcomes[Outcome.WRONG_GREEN] - outcomes[Outcome.NOT_EXTRACTED]) / disclosed
        if disclosed else 0.0,
        basis_mismatches=basis_mismatches, rows=rows, seconds=seconds,
        extra_fields=sorted(f"{f.field} {f.period or ''}".strip() for f in fields if (f.field, f.period) not in in_key),
    )


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def to_markdown(scores: Sequence[Score]) -> str:
    out = ["# Extraction accuracy against the answer key", ""]
    if any(s.role == "development" for s in scores):
        out += ["Documents marked development were used while building the extractor. Their scores show that "
                "the checks work; they do not measure accuracy on a new document.", ""]
    unchecked = [s.document for s in scores if not s.spot_checked_by]
    if unchecked:
        out += [f"Answer key not yet spot-checked by a person: {', '.join(unchecked)}.", ""]
    out += ["| Document | Role | Values in key | Silent errors (wrong GREEN) | GREEN precision | Automatic coverage "
            "| Right or sent to a person | Basis mismatches | Seconds |", "|---|---|---|---|---|---|---|---|---|"]
    for s in scores:
        out.append(f"| {s.document} | {s.role} | {s.total} | {s.silent_errors} | {_pct(s.green_precision)} | "
                   f"{_pct(s.auto_coverage)} | {_pct(s.caught_or_correct)} | {s.basis_mismatches} | "
                   f"{'' if s.seconds is None else f'{s.seconds:.1f}'} |")
    out += ["", "Automatic coverage: values extracted correctly and marked GREEN, out of the values the document "
            "discloses. Right or sent to a person: values that are correct, or were flagged AMBER/RED for review.", ""]
    for s in scores:
        out += [f"## {s.document}", "", "| Outcome | Count |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in s.counts.items() if v]
        problems = [r for r in s.rows if r.outcome not in {Outcome.CORRECT_GREEN, Outcome.PLACEHOLDER_OK}]
        if problems:
            out += ["", "| Field | Period | Expected | Extracted | Confidence | Outcome | Key page | Cited page |",
                    "|---|---|---|---|---|---|---|---|"]
            out += [f"| {r.field} | {r.period or ''} | {r.expected} | {r.got} | {r.confidence} | {r.outcome} | "
                    f"{r.key_page} | {r.cited_page or ''} |" for r in problems]
        if s.extra_fields:
            out += ["", f"Extracted but not in the key: {', '.join(s.extra_fields)}"]
        out.append("")
    return "\n".join(out)


def run_document(pdf: Path, doc_type: str, key: AnswerKey) -> Score:
    from capcheck.extract.candidates import load_specs
    from capcheck.extract.verify import to_records
    from capcheck.pipeline.extraction import analyse_pdf

    data = pdf.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != key.sha256:
        raise ValueError(f"{pdf.name}: file does not match the answer key (sha256 {digest[:16]})")
    started = time.perf_counter()
    analysis = analyse_pdf(data, doc_type)
    seconds = time.perf_counter() - started
    records = to_records(analysis.results, load_specs(doc_type)[1], uuid4(), uuid4(), pdf.name)
    return score(key, records, seconds)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--doc", action="append", required=True, metavar="PDF:DOC_TYPE:KEY",
                        help="document, its type and its answer key; repeat for each document")
    parser.add_argument("--out", type=Path, help="write the Markdown report here")
    parser.add_argument("--json", type=Path, help="write the full result as JSON here")
    args = parser.parse_args(argv)
    scores = []
    for spec in args.doc:
        m = _DOC_SPEC.match(spec)  # either path may start with a drive letter
        if not m:
            parser.error(f"--doc must be PDF:DOC_TYPE:KEY, got {spec!r}")
        pdf, doc_type, key_path = m.group("pdf", "doc_type", "key")
        scores.append(run_document(Path(pdf), doc_type, load_key(key_path)))
    report = to_markdown(scores)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the report contains [●] and ₹
    print(report)
    if args.out:
        args.out.write_text(report, "utf-8")
    if args.json:
        args.json.write_text(json.dumps([asdict(s) for s in scores], indent=2, default=str), "utf-8")
    return 1 if any(s.silent_errors for s in scores) else 0


if __name__ == "__main__":
    sys.exit(main())
