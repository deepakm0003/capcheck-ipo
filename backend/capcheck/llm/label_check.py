"""AI label check: the second reader in the dual-extractor design.

The rules extractor finds a value by matching a row label (for example "Restated Profit /
(Loss) for the period / year, net of tax") to a field. The model is asked one narrow
question per distinct label: does this label mean this field? Its answer can only be
matches / does_not_match / unsure, for label ids we supply, so it cannot introduce or change
a number. A "does_not_match" moves a GREEN value to AMBER for a person to look at; the model
can never raise a value's confidence.

Only short row labels and field definitions are sent, never page text.

In production the check runs in its own worker, apart from PDF parsing: the parsing worker
has no internet access by design. Parsing saves the rules result and a label map (which row
labels each value came from); the LLM worker asks the model about those labels and adds an
AMBER version of any GREEN value whose label it rejects.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from capcheck.domain.records import Confidence, ExtractedField, ValidationStatus, utcnow
from capcheck.extract.candidates import FieldSpec
from capcheck.extract.verify import FieldResult
from capcheck.llm.gateway import Gateway, LLMRequest
from capcheck.llm.safety import data_block, data_rules

VERDICTS = ("matches", "does_not_match", "unsure")

# Plain definitions the model checks labels against (Ind AS / SEBI ICDR terms).
DEFINITIONS = {
    "revenue_from_operations": "Revenue from operations (sales of goods and services), excluding other income",
    "other_income": "Other income (interest, gains and other non-operating income)",
    "total_income": "Total income = revenue from operations + other income",
    "total_expenses": "Total expenses for the period",
    "finance_costs": "Finance costs (interest and other borrowing costs)",
    "depreciation_amortisation": "Depreciation and amortisation expense",
    "profit_before_exceptional_items_and_tax": "Profit or loss before exceptional items and tax",
    "profit_before_tax": "Profit or loss before tax (after exceptional items)",
    "pat": "Profit or loss for the period after tax, before other comprehensive income",
    "eps_basic": "Basic earnings per equity share",
    "eps_diluted": "Diluted earnings per equity share",
    "total_assets": "Total assets",
    "total_equity": "Total equity (net worth)",
    "equity_share_capital": "Equity share capital (paid-up)",
    "long_term_borrowings": "Non-current (long-term) borrowings",
    "short_term_borrowings": "Current (short-term) borrowings",
    "cash_and_bank_balances": "Cash and cash equivalents / cash and bank balances",
    "ebitda_reported": "EBITDA as reported by the company",
    "pat_margin_reported": "PAT margin (%) as reported by the company",
    "roe_reported": "Return on equity (%) as reported by the company",
    "order_book": "Order book (value of confirmed orders not yet executed)",
}

SYSTEM = (
    "You review row labels taken from an Indian IPO offer document (red herring prospectus). For each "
    "label you are told which financial field a rules engine matched it to, with the field's definition. "
    "Answer whether the label means that field: matches, does_not_match, or unsure. Judge the meaning "
    "only; do not compute or state any numbers. Answer every label id exactly once."
)


@dataclass(frozen=True)
class LabelItem:
    id: str
    field: str
    label: str


@dataclass(frozen=True)
class LabelCheckOutcome:
    verdicts: dict[str, str]  # item id -> verdict
    items: list[LabelItem]
    provider: str
    model: str


LabelMap = list[list]  # [[field, period, [label, ...]], ...]  (JSON-safe, stored on the job)


def label_map_for(results: Sequence[FieldResult], specs: Sequence[FieldSpec]) -> LabelMap:
    """Which table row labels each checkable value was read from."""
    table_fields = {s.id for s in specs if s.kind == "table" and s.id in DEFINITIONS}
    out = []
    for r in results:
        if r.ocr:
            continue  # text read from a scan is never sent to a model
        labels = sorted({c.label.strip()[:160] for c in r.sources if c.label.strip()})
        if r.field in table_fields and labels:
            out.append([r.field, r.period, labels])
    return out


def items_from_map(label_map: LabelMap) -> list[LabelItem]:
    seen: dict[tuple[str, str], LabelItem] = {}
    for field, _period, labels in label_map:
        for label in labels:
            if field in DEFINITIONS and (field, label) not in seen:
                seen[(field, label)] = LabelItem(f"L{len(seen) + 1}", field, label)
    return list(seen.values())


def ask(gateway: Gateway, items: Sequence[LabelItem], *, ipo_id: UUID, classification: str,
        actor: str) -> LabelCheckOutcome:
    response = gateway.call(build_request(items), parser_for(items), ipo_id=ipo_id, classification=classification,
                            actor=actor)
    return LabelCheckOutcome(response.data, list(items), response.provider, response.model)


def downgrade_latest(latest: Sequence[ExtractedField], label_map: LabelMap, outcome: LabelCheckOutcome,
                     document_id: UUID) -> list[ExtractedField]:
    """New AMBER versions for GREEN, machine-made values from this document whose label the
    model rejected. Values a person reviewed, or read from another document, are left alone."""
    verdict = {(i.field, i.label): outcome.verdicts[i.id] for i in outcome.items}
    by_key = {(f.field, f.period): f for f in latest}
    out = []
    for field, period, labels in label_map:
        rec = by_key.get((field, period))
        if (rec is None or rec.created_by != "system" or rec.confidence is not Confidence.GREEN
                or rec.source is None or rec.source.document_id != document_id):
            continue
        rejected = sorted(lbl for lbl in labels if verdict.get((field, lbl)) == "does_not_match")
        if rejected:
            why = f"meaning: AI label check ({outcome.model}) says {rejected[0]!r} is not {field}"
            out.append(rec.model_copy(update={
                "id": uuid4(), "created_at": utcnow(), "confidence": Confidence.AMBER,
                "status": ValidationStatus.NEEDS_REVIEW, "checks_failed": (*rec.checks_failed, why),
                "reason": "AI label check: the row label may not mean this field"}))
    return out


def build_request(items: Sequence[LabelItem]) -> LLMRequest:
    lines = "\n".join(f"{i.id} | field: {i.field} ({DEFINITIONS[i.field]}) | label: {i.label}" for i in items)
    block, boundary = data_block(lines, "row_labels")
    ids = [i.id for i in items]
    schema = {
        "type": "object", "additionalProperties": False, "required": ["verdicts"],
        "properties": {"verdicts": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "verdict"],
            "properties": {"id": {"type": "string", "enum": ids},
                           "verdict": {"type": "string", "enum": list(VERDICTS)}},
        }}},
    }
    return LLMRequest(task="label_check", system=f"{SYSTEM}\n{data_rules(boundary)}",
                      user=f"Check each label.\n{block}", schema=schema, max_output_tokens=40 * len(items) + 200)


def parser_for(items: Sequence[LabelItem]):
    ids = {i.id for i in items}

    def parse(data: Any) -> dict[str, str]:
        if not isinstance(data, dict) or set(data) != {"verdicts"} or not isinstance(data["verdicts"], list):
            raise ValueError("reply is not {verdicts: [...]}")
        out: dict[str, str] = {}
        for v in data["verdicts"]:
            if not isinstance(v, dict) or set(v) != {"id", "verdict"}:
                raise ValueError(f"bad verdict entry {v!r}"[:200])
            if v["id"] not in ids or v["verdict"] not in VERDICTS or v["id"] in out:
                raise ValueError(f"unknown, repeated or invalid verdict {v!r}"[:200])
            out[v["id"]] = v["verdict"]
        if set(out) != ids:
            raise ValueError(f"missing verdicts for {sorted(ids - set(out))[:10]}")
        return out

    return parse
