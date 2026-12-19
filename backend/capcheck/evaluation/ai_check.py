"""Measure the AI label check and the background paragraphs of one model, document by document.

Every figure is read by rules in code, so a model cannot change the extraction score upwards. What
can be measured is whether it is a useful second reader:

- false alarms: labels read for the right field that the model rejects (each sends correct values
  to a person for nothing). Labels whose value disagrees with the answer key are left out.
- catches: the same labels paired on purpose with a field they are easily confused with ("Total
  income" offered as revenue from operations). The model should reject them.

    python -m capcheck.evaluation.ai_check --url http://localhost:11434 --model qwen3:8b \\
        --doc RHP.pdf:rhp:eval/answer_keys/tonbo_rhp.yaml --out report.md
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from capcheck.audit.chain import AuditLog, InMemoryAuditStore
from capcheck.config import AIMode
from capcheck.evaluation.score import _DOC_SPEC, Outcome, judge, load_key
from capcheck.llm.background import write_background
from capcheck.llm.gateway import AIUnavailable, AuditUsage, Gateway, OllamaProvider
from capcheck.llm.label_check import LabelItem, ask, items_from_map, label_map_for

# The field each label is offered as in the swap test: the one a careless reader would confuse it with.
CONFUSED_WITH = {
    "revenue_from_operations": "total_income", "other_income": "revenue_from_operations",
    "total_income": "revenue_from_operations", "total_expenses": "finance_costs",
    "finance_costs": "total_expenses", "depreciation_amortisation": "finance_costs",
    "profit_before_exceptional_items_and_tax": "pat", "profit_before_tax": "pat", "pat": "profit_before_tax",
    "eps_basic": "eps_diluted", "eps_diluted": "eps_basic", "total_assets": "total_equity",
    "total_equity": "total_assets", "equity_share_capital": "total_equity",
    "cash_and_bank_balances": "total_assets", "ebitda_reported": "profit_before_tax",
    "pat_margin_reported": "roe_reported", "roe_reported": "pat_margin_reported",
    "order_book": "revenue_from_operations",
}
BATCH = 24  # labels per request: a short list keeps a small model on the task


@dataclass(frozen=True)
class AICheck:
    file_name: str
    role: str
    labels: Counter  # verdicts on labels read for the right field
    swapped: Counter  # verdicts on the same labels offered as another field
    rejected: tuple[str, ...]  # false alarms, as "field: label"
    missed: tuple[str, ...]  # swaps the model accepted
    paragraphs_kept: int
    paragraphs_asked: int
    refusals: tuple[str, ...]
    seconds_labels: float
    seconds_paragraphs: float


def swapped_items(items: Sequence[LabelItem]) -> list[LabelItem]:
    """Each label offered as a field it does not mean. Labels that name both figures ("Basic and
    diluted") and plain "Borrowings" rows, whose side is read from the heading above, have no wrong
    answer to offer and are left out."""
    pairs = {(i.field, i.label.lower()) for i in items}
    out = []
    for i in items:
        other = CONFUSED_WITH.get(i.field)
        low = i.label.lower()
        if other is None or (other, low) in pairs or ("basic" in low and "diluted" in low):
            continue
        out.append(LabelItem(f"S{len(out) + 1}", other, i.label))
    return out


def _verdicts(gateway: Gateway, items: Sequence[LabelItem]) -> dict[str, str]:
    out: dict[str, str] = {}
    for at in range(0, len(items), BATCH):
        part = items[at:at + BATCH]
        try:  # a new id per request: the token cap is per IPO and this run is a measurement
            out |= ask(gateway, part, ipo_id=uuid4(), classification="public", actor="evaluation").verdicts
        except AIUnavailable:
            out |= {i.id: "no answer" for i in part}
    return out


def check_document(pdf: Path, doc_type: str, key_path: Path, gateway: Gateway) -> AICheck:
    from capcheck.extract.candidates import load_specs
    from capcheck.extract.verify import to_records
    from capcheck.pipeline.extraction import analyse_pdf

    key = load_key(key_path)
    data = pdf.read_bytes()
    if hashlib.sha256(data).hexdigest() != key.sha256:
        raise SystemExit(f"{pdf.name} is not the document {key_path.name} was written for")
    analysis = analyse_pdf(data, doc_type)
    specs = analysis.specs or load_specs(doc_type)[1]
    records = to_records(analysis.results, specs, uuid4(), uuid4(), pdf.name)
    got = {(r.field, r.period): r for r in records}
    wrong = {(v.field, v.period) for v in key.values
             if judge(v, got.get((v.field, v.period))) in (Outcome.WRONG_GREEN, Outcome.WRONG_REVIEW)}
    label_map = [entry for entry in label_map_for(analysis.results, specs) if (entry[0], entry[1]) not in wrong]
    items = items_from_map(label_map)
    swaps = swapped_items(items)

    started = time.perf_counter()
    right = _verdicts(gateway, items)
    seconds_labels = time.perf_counter() - started
    other = _verdicts(gateway, swaps)
    started = time.perf_counter()
    drafts, skipped = write_background(gateway, records, ipo_id=uuid4(), classification="public", actor="evaluation")
    return AICheck(
        pdf.name, key.role, Counter(right.values()), Counter(other.values()),
        tuple(f"{i.field}: {i.label}" for i in items if right[i.id] == "does_not_match"),
        tuple(f"{i.label} (offered as {i.field})" for i in swaps if other[i.id] == "matches"),
        len(drafts), len(drafts) + len(skipped), tuple(f"{t}: {why}" for t, why in skipped.items()),
        seconds_labels, time.perf_counter() - started)


def to_markdown(model: str, checks: Sequence[AICheck]) -> str:
    def row(name: str, part: Sequence[AICheck]) -> str:
        right, other = sum((c.labels for c in part), Counter()), sum((c.swapped for c in part), Counter())
        return (f"| {name} | {right.total()} | {right['matches']} | {right['unsure']} | {right['no answer']} | "
                f"{right['does_not_match']} | {other['does_not_match']} of {other.total()} | {other['matches']} | "
                f"{sum(c.paragraphs_kept for c in part)} of {sum(c.paragraphs_asked for c in part)} | "
                f"{sum(c.seconds_labels for c in part):.0f} | {sum(c.seconds_paragraphs for c in part):.0f} |")
    out = [f"# AI label check and background text: {model}", "",
           "| Document | Labels | Accepted | Unsure | No answer | False alarms | Swaps caught | Swaps missed | "
           "Paragraphs kept | Label check (s) | Paragraphs (s) |", "|" + "---|" * 11]
    out += [row(f"{c.file_name} ({c.role})", [c]) for c in checks]
    out.append(row("**Total**", checks))
    for title, lines in (("False alarms", [f"{c.file_name}: {x}" for c in checks for x in c.rejected]),
                         ("Swaps missed", [f"{c.file_name}: {x}" for c in checks for x in c.missed]),
                         ("Paragraphs refused", [f"{c.file_name}: {x}" for c in checks for x in c.refusals])):
        if lines:
            out += ["", f"## {title}", "", *(f"- {x}" for x in lines)]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--doc", action="append", required=True, metavar="PDF:DOC_TYPE:KEY")
    parser.add_argument("--url", default="http://localhost:11434", help="Ollama server")
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    audit = AuditLog(InMemoryAuditStore())
    gateway = Gateway(mode=AIMode.LOCAL_ONLY, remote=None, local=OllamaProvider(args.url, args.model, args.timeout),
                      audit=audit, ledger=AuditUsage(audit), max_tokens_per_ipo=1_000_000, budget_usd_per_ipo=None)
    checks = []
    for spec in args.doc:
        m = _DOC_SPEC.match(spec)
        if not m:
            parser.error(f"--doc must be PDF:DOC_TYPE:KEY, got {spec!r}")
        checks.append(check_document(Path(m["pdf"]), m["doc_type"], Path(m["key"]), gateway))
        print(f"{m['pdf']}: done", file=sys.stderr)
    report = to_markdown(args.model, checks)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
