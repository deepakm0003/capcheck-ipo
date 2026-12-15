"""AI-written prose for the IC note's background: promoter background, business background,
overview, products, competitive strengths and key strategies.

The model is given only verbatim passages of the RHP that the rules extractor read and
cited (capcheck.extract.passages), and asked for one short paragraph in plain English. Its
text is kept only if it carries no digit and no number in words-as-figures, and no word of
advice; otherwise the reply is discarded and the note falls back to the passages as
printed. The prose is stored as a field of its own (ai_text_<topic>), AMBER until a person
reviews it, with the pages it summarises and a digest of the material, so a later
extraction that changes the material marks the text out of date.

The model never writes a number: the guard rejects any reply with one.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from capcheck.domain.records import Confidence, Criticality, ExtractedField, SourceRef, ValidationStatus
from capcheck.engine.working import usable
from capcheck.llm.gateway import AIUnavailable, Gateway, LLMRequest
from capcheck.llm.safety import data_block, data_rules, number_guard

MAX_CHARS = 1200
PREFIX = "ai_text_"

# topic -> (title in the note, fields whose text is the material)
TOPICS: dict[str, tuple[str, tuple[str, ...]]] = {
    "promoters": ("Promoter background", ("promoter_",)),
    "history": ("Business background", ("passage_history",)),
    "overview": ("Business overview", ("passage_overview",)),
    "products": ("Products", ("passage_products",)),
    "strengths": ("Competitive strengths", ("passage_strengths", "strength_")),
    "strategies": ("Key business strategies", ("passage_strategies", "strategy_")),
}
ADVICE_WORDS = ("recommend", "invest", "buy", "sell", "attractive", "compelling", "should", "opportunity",
                "upside", "outperform")
_ADVICE = re.compile(r"\b(?:" + "|".join(ADVICE_WORDS) + r")\w*", re.I)
_NUMBER_WORDS = re.compile(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
                           r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
                           r"eighty|ninety|hundred|thousand|million|billion|crore|lakh)\b", re.I)

SYSTEM = (
    "You write one short paragraph for a bank's investment committee note, in plain English, from passages "
    "copied from an Indian IPO offer document (red herring prospectus). Rules: use only what the passages say; "
    "add no fact, name or claim that is not in them. Write no digit and no number of any kind: no amounts, "
    "years, percentages, counts, ages or ordinals, and no number words such as 'two' or 'million'; say "
    "'several' or leave the figure out. Give no opinion, no recommendation and no advice: never use the words "
    "recommend, invest, buy, sell, attractive, compelling, should, opportunity or upside. Three to five "
    f"sentences, under {MAX_CHARS} characters. Reply as JSON: {{\"text\": \"...\"}}."
)


@dataclass(frozen=True)
class Draft:
    topic: str
    text: str
    material: list[ExtractedField]
    provider: str
    model: str


def is_material(topic: str, field_id: str) -> bool:
    _, prefixes = TOPICS[topic]
    return any(field_id == p or (p.endswith("_") and field_id.startswith(p)) for p in prefixes)


def material_for(fields: Sequence[ExtractedField], topic: str) -> list[ExtractedField]:
    """The verified text passages the model may summarise for a topic, in field order."""
    out = [f for f in fields if f.period is None and isinstance(f.value, str) and f.unit == "text"
           and is_material(topic, f.field) and usable(f) and f.source is not None
           and "ocr" not in f.extractors]  # text read from a scan is never sent to a model
    return sorted(out, key=lambda f: f.field)


def topics_with_material(fields: Sequence[ExtractedField]) -> list[str]:
    return [t for t in TOPICS if material_for(fields, t)]


def material_digest(material: Sequence[ExtractedField]) -> str:
    h = hashlib.sha256()
    for f in material:
        h.update(f"{f.field}\x00{f.value}\x00".encode())
    return h.hexdigest()[:16]


def pages_of(material: Sequence[ExtractedField]) -> list[int]:
    return sorted({f.source.page for f in material if f.source is not None})


def check_text(text: str) -> list[str]:
    """Why a reply is refused: a figure, a number word, a word of advice, or the wrong length."""
    problems = []
    guard = number_guard(text, ())
    if guard.numbers:
        problems.append(f"number guard: figure(s) {', '.join(guard.numbers[:5])}")
    if m := _NUMBER_WORDS.search(text):
        problems.append(f"number guard: number word '{m.group(0)}'")
    if m := _ADVICE.search(text):
        problems.append(f"advice guard: '{m.group(0)}'")
    if not text.strip() or len(text) > MAX_CHARS * 1.25:
        problems.append("length: empty or too long")
    return problems


def build_request(topic: str, material: Sequence[ExtractedField]) -> LLMRequest:
    title, _ = TOPICS[topic]
    lines = "\n\n".join(f"[{f.field}, page {f.source.page if f.source else '?'}] {f.value}" for f in material)
    block, boundary = data_block(lines, "rhp_passages")
    schema = {"type": "object", "additionalProperties": False, "required": ["text"],
              "properties": {"text": {"type": "string", "maxLength": MAX_CHARS}}}
    return LLMRequest(task=f"background_{topic}", system=f"{SYSTEM}\n{data_rules(boundary)}",
                      user=f"Topic: {title}.\n{block}", schema=schema, max_output_tokens=600)


def parse(data: Any) -> str:
    if not isinstance(data, dict) or set(data) != {"text"} or not isinstance(data["text"], str):
        raise ValueError("reply is not {text: ...}")
    text = " ".join(data["text"].split())
    problems = check_text(text)
    if problems:
        raise ValueError("; ".join(problems))
    return text


def write_background(gateway: Gateway, fields: Sequence[ExtractedField], *, ipo_id: UUID, classification: str,
                     actor: str) -> tuple[list[Draft], dict[str, str]]:
    """One draft per topic with material; topics whose replies fail the guards are skipped with the reason."""
    drafts, skipped = [], {}
    for topic in TOPICS:
        material = material_for(fields, topic)
        if not material:
            continue
        try:
            response = gateway.call(build_request(topic, material), parse, ipo_id=ipo_id,
                                    classification=classification, actor=actor)
        except AIUnavailable as exc:
            skipped[topic] = str(exc)[:300]
            continue
        drafts.append(Draft(topic, response.data, material, response.provider, response.model))
    return drafts, skipped


def to_fields(drafts: Sequence[Draft], *, ipo_id: UUID, document_id: UUID, file_name: str) -> list[ExtractedField]:
    """AI text as fields: AMBER, needing review, citing the first passage and listing every page."""
    out = []
    for d in drafts:
        first = d.material[0].source
        if first is None:
            continue
        pages = pages_of(d.material)
        out.append(ExtractedField(
            ipo_id=ipo_id, field=f"{PREFIX}{d.topic}", value=d.text, unit="text", period=None,
            source=SourceRef(document_id=document_id, file_name=file_name, page=first.page, bbox=first.bbox,
                             quote=first.quote),
            extractors=("ai",), confidence=Confidence.AMBER, status=ValidationStatus.NEEDS_REVIEW,
            criticality=Criticality.NON_CRITICAL,
            checks_passed=("number guard: no figure", "advice guard: no advice word",
                           f"material: {material_digest(d.material)}"),
            note=f"AI TEXT written by {d.model} over {file_name} pages {', '.join(map(str, pages))} "
                 f"({', '.join(f.field for f in d.material)}); a person reviews it", created_by=f"ai:{d.model}"))
    return out


def current(fields: Sequence[ExtractedField], topic: str) -> tuple[ExtractedField | None, list[ExtractedField], bool]:
    """The AI text for a topic, its material as it stands, and whether the text still matches it."""
    material = material_for(fields, topic)
    text = next((f for f in fields if f.field == f"{PREFIX}{topic}" and f.period is None), None)
    if text is None or not isinstance(text.value, str):
        return None, material, False
    fresh = f"material: {material_digest(material)}" in text.checks_passed
    return text, material, fresh
