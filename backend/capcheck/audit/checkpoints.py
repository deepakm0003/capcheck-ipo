"""Signed checkpoints of the audit log, issued by the running app.

A hash chain shows that no past event was edited, but not that the newest events were not
deleted, nor that someone with database access rebuilt the whole chain. A checkpoint signs the
sequence number and hash of the newest event with an Ed25519 key the database never holds, and
is kept outside the database. Verifying the log against the latest checkpoint catches both.

The app signs one after each checker decision (approve or return) and when an admin asks.
Where the checkpoints live:
  file    an append-only JSON-lines file on its own volume (Docker); on AWS the same lines go
          to an S3 bucket with Object Lock, which is not built yet
  memory  for the in-memory development store, which loses its log on restart anyway

The key: CAPCHECK_AUDIT_SIGNING_KEY_PATH, a PEM Ed25519 private key (make one with
`python -m capcheck.audit.checkpoints new-key PATH`; Docker makes it on first start, on the
`audit` volume). With the in-memory store and no key, the
app makes a key for the life of the process so the feature can be shown; with PostgreSQL and
no key, checkpoints are off and the audit check says so.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Protocol

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from capcheck.audit.chain import AuditLog, Checkpoint, VerifyResult, issue_checkpoint, verify_against_checkpoint


class CheckpointSink(Protocol):
    def append(self, checkpoint: Checkpoint) -> None: ...
    def latest(self) -> Checkpoint | None: ...
    def count(self) -> int: ...


class MemorySink:
    def __init__(self) -> None:
        self._items: list[Checkpoint] = []
        self._lock = threading.Lock()

    def append(self, checkpoint: Checkpoint) -> None:
        with self._lock:
            self._items.append(checkpoint)

    def latest(self) -> Checkpoint | None:
        return self._items[-1] if self._items else None

    def count(self) -> int:
        return len(self._items)


class FileSink:
    """One JSON object per line, only ever appended to."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, checkpoint: Checkpoint) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(checkpoint.to_dict(), sort_keys=True) + "\n")

    def _lines(self) -> list[str]:
        if not self.path.exists():
            return []
        return [line for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def latest(self) -> Checkpoint | None:
        lines = self._lines()
        return Checkpoint(**json.loads(lines[-1])) if lines else None

    def count(self) -> int:
        return len(self._lines())


class Checkpoints:
    def __init__(self, key: Ed25519PrivateKey, sink: CheckpointSink, *, ephemeral: bool = False):
        self._key, self.sink, self.ephemeral = key, sink, ephemeral

    @property
    def public_key(self) -> Ed25519PublicKey:
        return self._key.public_key()

    def public_key_pem(self) -> str:
        return self.public_key.public_bytes(serialization.Encoding.PEM,
                                            serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")

    def issue(self, audit: AuditLog) -> Checkpoint | None:
        events = audit.store.all()
        if not events:
            return None
        checkpoint = issue_checkpoint(events, self._key)
        self.sink.append(checkpoint)
        return checkpoint

    def verify(self, audit: AuditLog) -> tuple[Checkpoint | None, VerifyResult | None]:
        latest = self.sink.latest()
        if latest is None:
            return None, None
        return latest, verify_against_checkpoint(audit.store.all(), latest, self.public_key)


def load_key(path: str | Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(f"{path} is not an Ed25519 private key")
    return key


def new_key(path: str | Path) -> None:
    target = Path(path)
    if target.exists():
        raise SystemExit(f"{target} exists; not overwritten")
    target.parent.mkdir(parents=True, exist_ok=True)
    pem = Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption())
    target.write_bytes(pem)
    try:
        target.chmod(0o600)
    except OSError:  # Windows: permissions come from the folder
        pass


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in {"new-key", "ensure-key"}:
        raise SystemExit("usage: python -m capcheck.audit.checkpoints new-key|ensure-key PATH")
    if sys.argv[1] == "ensure-key" and Path(sys.argv[2]).exists():
        load_key(sys.argv[2])  # fails loudly if the file is not an Ed25519 key
        print(f"audit signing key present at {sys.argv[2]}")
    else:
        new_key(sys.argv[2])
        print(f"Ed25519 signing key written to {sys.argv[2]}. Keep it out of the repository and the database.")
