"""PostgreSQL-backed audit store.

Writers take a transaction-scoped advisory lock, so two requests can never read the same
head and fork the chain. Rows are append-only (enforced by triggers and role grants).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from capcheck.db.models import AuditEventRow
from capcheck.domain.records import AuditEvent

AUDIT_LOCK_KEY = 0x0CA9C4EC  # arbitrary constant shared by every writer


def _to_event(row: AuditEventRow) -> AuditEvent:
    return AuditEvent(
        seq=row.seq, actor=row.actor, role=row.role, action=row.action, entity=row.entity,
        entity_id=row.entity_id, before=row.before, after=row.after, reason=row.reason,
        version=row.version, ts=row.ts, prev_hash=row.prev_hash, hash=row.hash,
    )


class _Writer:
    def __init__(self, session: Session):
        self.session = session

    def last(self) -> AuditEvent | None:
        row = self.session.scalars(select(AuditEventRow).order_by(AuditEventRow.seq.desc()).limit(1)).first()
        return _to_event(row) if row else None

    def append(self, event: AuditEvent) -> None:
        self.session.add(AuditEventRow(**event.model_dump()))


class PostgresAuditStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    @contextmanager
    def writer(self) -> Iterator[_Writer]:
        with Session(self.engine) as session, session.begin():
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": AUDIT_LOCK_KEY})
            yield _Writer(session)

    def all(self) -> list[AuditEvent]:
        with Session(self.engine) as session:
            rows = session.scalars(select(AuditEventRow).order_by(AuditEventRow.seq)).all()
            return [_to_event(r) for r in rows]
