"""Builds the shared services (repository, object store, audit log, scanner) from settings.
The API and the background worker both use these, so they always see the same data."""

from __future__ import annotations

from functools import lru_cache

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from capcheck.audit.chain import AuditLog, InMemoryAuditStore
from capcheck.audit.checkpoints import Checkpoints, FileSink, MemorySink, load_key
from capcheck.config import get_settings
from capcheck.ingest.scan import ClamdScanner, NoScanner, VirusScanner
from capcheck.ingest.storage import LocalStore, ObjectStore, S3Store
from capcheck.store.repo import InMemoryRepository, Repository


@lru_cache
def _engine():
    from sqlalchemy import create_engine

    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_repo() -> Repository:
    if get_settings().repository == "postgres":
        from capcheck.store.sql import SqlRepository

        return SqlRepository(_engine())
    return InMemoryRepository()


@lru_cache
def get_audit_log() -> AuditLog:
    if get_settings().repository == "postgres":
        from capcheck.db.audit_store import PostgresAuditStore

        return AuditLog(PostgresAuditStore(_engine()))
    return AuditLog(InMemoryAuditStore())


@lru_cache
def get_checkpoints() -> Checkpoints | None:
    """Signed audit checkpoints. Off with PostgreSQL and no key; with the in-memory store and no
    key, a key made for the life of the process (the log itself lives no longer)."""
    s = get_settings()
    sink = FileSink(s.audit_checkpoint_path) if s.audit_checkpoint_path else MemorySink()
    if s.audit_signing_key_path:
        return Checkpoints(load_key(s.audit_signing_key_path), sink)
    if s.repository != "postgres":
        return Checkpoints(Ed25519PrivateKey.generate(), sink, ephemeral=True)
    return None


@lru_cache
def get_store() -> ObjectStore:
    s = get_settings()
    if s.storage_backend == "s3":
        return S3Store(s.s3_bucket, s.s3_endpoint_url,
                       s.s3_access_key.get_secret_value() if s.s3_access_key else None,
                       s.s3_secret_key.get_secret_value() if s.s3_secret_key else None, s.s3_kms_key_id)
    return LocalStore(s.local_storage_dir)


def get_scanner() -> VirusScanner:
    s = get_settings()
    return ClamdScanner(s.clamd_host, s.clamd_port) if s.clamd_host else NoScanner()
