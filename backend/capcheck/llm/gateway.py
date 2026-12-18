"""LLM gateway: one door for every model call.

- Three modes (the AI kill switch): remote, local_only, deterministic_only.
- Routing by data classification: only documents marked public may go to the external API;
  internal and confidential ones go to the local model or nowhere.
- Structured output only: every call carries a JSON schema and the reply is validated by
  the caller's parser before anything uses it. No tools are given to the model.
- Every attempt is written to the audit log with hashes of the prompt and reply (never the
  text itself), the route and why, tokens, cost when prices are configured, and latency.
- A per-IPO token cap, and a USD budget when prices are configured, stop runaway spend.

Callers must treat AIUnavailable as normal: the rules extractor and the engine work alone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import httpx

from capcheck.config import AIMode, Settings

log = logging.getLogger(__name__)

PUBLIC = "public"


class AIUnavailable(Exception):
    """No model may or can be used for this call; continue without AI."""


class BudgetExceeded(AIUnavailable):
    pass


class InvalidOutput(Exception):
    """The model replied, but not in the required shape. The reply is discarded."""


@dataclass(frozen=True)
class LLMRequest:
    task: str
    system: str
    user: str
    schema: dict[str, Any]
    max_output_tokens: int = 2000

    @property
    def prompt_sha256(self) -> str:
        return hashlib.sha256(f"{self.system}\n\x00\n{self.user}".encode()).hexdigest()


@dataclass(frozen=True)
class LLMReply:
    content: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class LLMResponse:
    data: Any
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None


class Provider(Protocol):
    name: str
    model: str
    location: str  # "remote" (external API) or "local" (inside the bank's network)

    def complete(self, request: LLMRequest) -> LLMReply: ...


class OpenAIProvider:
    """OpenAI Chat Completions with a strict JSON schema. store=false: the request is not kept
    for later use in the provider's dashboard."""

    name, location = "openai", "remote"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1",
                 timeout_s: float = 60.0, transport: httpx.BaseTransport | None = None):
        self.model = model
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport,
                                    headers={"Authorization": f"Bearer {api_key}"})

    def complete(self, request: LLMRequest) -> LLMReply:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": request.system}, {"role": "user", "content": request.user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": request.task, "schema": request.schema, "strict": True}},
            "max_completion_tokens": request.max_output_tokens,
            "store": False,
        }
        r = self._client.post("/chat/completions", json=body)
        r.raise_for_status()
        payload = r.json()
        message = payload["choices"][0]["message"]
        if message.get("refusal"):
            raise InvalidOutput(f"model refused: {str(message['refusal'])[:200]}")
        usage = payload.get("usage", {})
        return LLMReply(message.get("content") or "", int(usage.get("prompt_tokens", 0)),
                        int(usage.get("completion_tokens", 0)))


class OllamaProvider:
    """Local model served by Ollama, constrained to the same JSON schema."""

    name, location = "ollama", "local"

    def __init__(self, url: str, model: str, timeout_s: float = 120.0, transport: httpx.BaseTransport | None = None):
        self.model = model
        self._client = httpx.Client(base_url=url, timeout=timeout_s, transport=transport)

    def complete(self, request: LLMRequest) -> LLMReply:
        body = {
            # think: False turns off the reasoning trace of models such as Qwen3, so the reply is
            # only the JSON the schema asks for (and a CPU-only server answers in time).
            "model": self.model, "stream": False, "format": request.schema, "think": False,
            "options": {"temperature": 0, "num_predict": request.max_output_tokens},
            "messages": [{"role": "system", "content": request.system}, {"role": "user", "content": request.user}],
        }
        r = self._client.post("/api/chat", json=body)
        r.raise_for_status()
        payload = r.json()
        return LLMReply(payload["message"]["content"], int(payload.get("prompt_eval_count", 0)),
                        int(payload.get("eval_count", 0)))


@dataclass(frozen=True)
class Route:
    providers: tuple[Provider, ...]  # tried in order
    reason: str


def route(mode: AIMode, classification: str, remote: Provider | None, local: Provider | None) -> Route:
    if mode is AIMode.DETERMINISTIC_ONLY:
        return Route((), "AI switched off (deterministic_only)")
    if mode is AIMode.LOCAL_ONLY:
        return Route((local,), "local_only mode") if local else Route((), "local_only mode, no local model configured")
    if classification == PUBLIC and remote:
        # Public data may also go to the local model if the external API fails.
        return Route(tuple(p for p in (remote, local) if p), "public document: external API allowed")
    if local:
        why = "remote API not configured" if classification == PUBLIC else f"{classification} document: local only"
        return Route((local,), why)
    return Route((), f"{classification} document and no local model configured")


class UsageLedger(Protocol):
    def used(self, ipo_id: UUID) -> tuple[int, float]: ...  # tokens, usd


class AuditUsage:
    """Tokens and cost already spent on an IPO, summed from the audit log (shared by the API
    and the worker, so the cap holds across processes)."""

    def __init__(self, audit: Any):
        self.audit = audit

    def used(self, ipo_id: UUID) -> tuple[int, float]:
        tokens, usd = 0, 0.0
        for e in self.audit.store.all():
            if e.action == "llm_call" and e.entity_id == str(ipo_id) and e.after:
                tokens += int(e.after.get("input_tokens", 0)) + int(e.after.get("output_tokens", 0))
                usd += float(e.after.get("cost_usd") or 0.0)
        return tokens, usd


class Gateway:
    def __init__(self, *, mode: AIMode, remote: Provider | None, local: Provider | None, audit: Any,
                 ledger: UsageLedger, max_tokens_per_ipo: int, budget_usd_per_ipo: float | None,
                 price_in_per_mtok: float | None = None, price_out_per_mtok: float | None = None):
        self.mode, self.remote, self.local, self.audit, self.ledger = mode, remote, local, audit, ledger
        self.max_tokens, self.budget = max_tokens_per_ipo, budget_usd_per_ipo
        self.price_in, self.price_out = price_in_per_mtok, price_out_per_mtok

    def _cost(self, provider: Provider, reply: LLMReply) -> float | None:
        if provider.location == "local":
            return 0.0
        if self.price_in is None or self.price_out is None:
            return None  # prices not configured: tokens are still capped
        return (reply.input_tokens * self.price_in + reply.output_tokens * self.price_out) / 1_000_000

    def _check_budget(self, ipo_id: UUID) -> None:
        tokens, usd = self.ledger.used(ipo_id)
        if tokens >= self.max_tokens:
            raise BudgetExceeded(f"token cap reached for this IPO ({tokens} of {self.max_tokens})")
        if self.budget is not None and self.price_in is not None and usd >= self.budget:
            raise BudgetExceeded(f"budget reached for this IPO (USD {usd:.4f} of {self.budget})")

    def call(self, request: LLMRequest, parse: Callable[[Any], Any], *, ipo_id: UUID, classification: str,
             actor: str) -> LLMResponse:
        """Run the request on the first allowed provider whose reply parses. Raises AIUnavailable
        when none may be used or all fail; the caller then continues without AI."""
        chosen = route(self.mode, classification, self.remote, self.local)
        if not chosen.providers:
            raise AIUnavailable(chosen.reason)
        self._check_budget(ipo_id)
        failures = []
        for provider in chosen.providers:
            started = time.perf_counter()
            entry: dict[str, Any] = {"task": request.task, "provider": provider.name, "model": provider.model,
                                     "location": provider.location, "route": chosen.reason,
                                     "classification": classification, "prompt_sha256": request.prompt_sha256}
            try:
                reply = provider.complete(request)
                entry.update(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                             cost_usd=self._cost(provider, reply),
                             response_sha256=hashlib.sha256(reply.content.encode()).hexdigest())
                try:
                    data = parse(json.loads(reply.content))
                except (ValueError, KeyError, TypeError) as exc:
                    raise InvalidOutput(str(exc)[:300]) from exc
                entry["outcome"] = "ok"
                return LLMResponse(data, provider.name, provider.model, reply.input_tokens, reply.output_tokens,
                                   entry["cost_usd"])
            except (httpx.HTTPError, InvalidOutput, KeyError, IndexError, TypeError, ValueError) as exc:
                entry["outcome"] = f"{type(exc).__name__}: {str(exc)[:300]}"
                failures.append(f"{provider.name}: {entry['outcome']}")
                log.warning("llm call failed on %s: %s", provider.name, entry["outcome"])
            finally:
                entry["latency_ms"] = round((time.perf_counter() - started) * 1000)
                self.audit.record(actor=actor, role="system", action="llm_call", entity="ipo",
                                  entity_id=str(ipo_id), after=entry)
        raise AIUnavailable("; ".join(failures))


def build_gateway(settings: Settings, audit: Any) -> Gateway:
    remote = (OpenAIProvider(settings.openai_api_key.get_secret_value(), settings.openai_model,
                             settings.openai_base_url, settings.llm_timeout_s)
              if settings.openai_api_key else None)
    local = (OllamaProvider(settings.ollama_url, settings.ollama_model, settings.ollama_timeout_s)
             if settings.ollama_url else None)
    return Gateway(mode=settings.ai_mode, remote=remote, local=local, audit=audit, ledger=AuditUsage(audit),
                   max_tokens_per_ipo=settings.llm_max_tokens_per_ipo,
                   budget_usd_per_ipo=settings.llm_budget_usd_per_ipo,
                   price_in_per_mtok=settings.openai_price_input_usd_per_mtok,
                   price_out_per_mtok=settings.openai_price_output_usd_per_mtok)
