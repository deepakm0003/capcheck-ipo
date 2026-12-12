"""Tamper-evident audit log.

Each event stores the SHA-256 of the previous event, so editing any past event breaks
every hash after it. A hash chain alone cannot detect someone deleting the newest
events or recomputing the whole chain, so the log also issues signed checkpoints
(sequence number, head hash, count) with an Ed25519 key. Checkpoints are written outside
the database (S3 Object Lock in production), and verification compares the log with the
latest checkpoint.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from capcheck.domain.records import AuditEvent

GENESIS_HASH = "0" * 64


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)  # exact; never a binary float
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot canonicalise {type(value).__name__}")


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8, decimals as strings
    (RFC 8785 style; numbers are pre-stringified so float formatting never matters)."""
    return json.dumps(obj, default=_default, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def event_hash(prev_hash: str, body: dict[str, Any]) -> str:
    return hashlib.sha256(prev_hash.encode("ascii") + canonical_json(body)).hexdigest()


def _body(event: AuditEvent) -> dict[str, Any]:
    return event.model_dump(exclude={"hash"})


class AuditWriter(Protocol):
    def last(self) -> AuditEvent | None: ...
    def append(self, event: AuditEvent) -> None: ...


class AuditStore(Protocol):
    def writer(self) -> AbstractContextManager[AuditWriter]:
        """Exclusive write section: reading the head and appending must not interleave."""
        ...

    def all(self) -> list[AuditEvent]: ...


class InMemoryAuditStore:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    @contextmanager
    def writer(self) -> Iterator[InMemoryAuditStore]:
        with self._lock:
            yield self

    def append(self, event: AuditEvent) -> None:
        self._events.append(event)

    def all(self) -> list[AuditEvent]:
        return list(self._events)

    def last(self) -> AuditEvent | None:
        return self._events[-1] if self._events else None


def _json_safe(value: dict | None) -> dict | None:
    """Store exactly what is hashed: decimals and dates become strings before hashing, so
    a JSON round trip through the database gives back the same bytes."""
    return None if value is None else json.loads(canonical_json(value))


class AuditLog:
    def __init__(self, store: AuditStore):
        self.store = store

    def record(self, *, actor: str, role: str, action: str, entity: str, entity_id: str | None = None,
               before: dict | None = None, after: dict | None = None, reason: str | None = None,
               version: int | None = None) -> AuditEvent:
        with self.store.writer() as w:
            last = w.last()
            seq = last.seq + 1 if last else 1
            prev = last.hash if last else GENESIS_HASH
            draft = AuditEvent(seq=seq, actor=actor, role=role, action=action, entity=entity,
                               entity_id=entity_id, before=_json_safe(before), after=_json_safe(after),
                               reason=reason, version=version, prev_hash=prev, hash="pending")
            event = draft.model_copy(update={"hash": event_hash(prev, _body(draft))})
            w.append(event)
            return event


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str = "chain intact"


def verify_chain(events: Iterable[AuditEvent]) -> VerifyResult:
    prev, expected_seq, n = GENESIS_HASH, 1, 0
    for event in events:
        n += 1
        if event.seq != expected_seq:
            return VerifyResult(False, n, event.seq, f"sequence gap: expected {expected_seq}")
        if event.prev_hash != prev:
            return VerifyResult(False, n, event.seq, "prev_hash does not match the previous event")
        if event_hash(prev, _body(event)) != event.hash:
            return VerifyResult(False, n, event.seq, "event content does not match its hash")
        prev, expected_seq = event.hash, expected_seq + 1
    return VerifyResult(True, n)


# --- Signed checkpoints ---------------------------------------------------------------


@dataclass(frozen=True)
class Checkpoint:
    seq: int
    head_hash: str
    issued_at: str
    signature: str  # base64 Ed25519 signature over the canonical payload

    def payload(self) -> bytes:
        return canonical_json({"seq": self.seq, "head_hash": self.head_hash, "issued_at": self.issued_at})

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "head_hash": self.head_hash, "issued_at": self.issued_at,
                "signature": self.signature}


def issue_checkpoint(events: list[AuditEvent], key: Ed25519PrivateKey) -> Checkpoint:
    if not events:
        raise ValueError("nothing to checkpoint")
    head = events[-1]
    issued = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    unsigned = Checkpoint(head.seq, head.hash, issued, "")
    sig = base64.b64encode(key.sign(unsigned.payload())).decode("ascii")
    return Checkpoint(head.seq, head.hash, issued, sig)


def verify_against_checkpoint(events: list[AuditEvent], checkpoint: Checkpoint,
                              public_key: Ed25519PublicKey) -> VerifyResult:
    """Detects tail deletion and whole-chain rewrites that a plain chain check misses."""
    try:
        public_key.verify(base64.b64decode(checkpoint.signature), checkpoint.payload())
    except InvalidSignature:
        return VerifyResult(False, 0, None, "checkpoint signature invalid")

    chain = verify_chain(events)
    if not chain.ok:
        return chain
    if len(events) < checkpoint.seq:
        return VerifyResult(False, len(events), len(events) + 1,
                            f"log truncated: checkpoint covers {checkpoint.seq} events, log has {len(events)}")
    if events[checkpoint.seq - 1].hash != checkpoint.head_hash:
        return VerifyResult(False, len(events), checkpoint.seq,
                            "history rewritten: hash at checkpoint differs from signed head")
    return VerifyResult(True, len(events), None, f"chain intact and matches checkpoint at seq {checkpoint.seq}")
