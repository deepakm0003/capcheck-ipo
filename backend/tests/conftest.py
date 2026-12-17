"""Shared fixtures. Database tests need CAPCHECK_TEST_DATABASE_URL (owner role) and
CAPCHECK_TEST_APP_DATABASE_URL (app role); scripts/test-db.sh starts a throwaway database."""

import os

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from capcheck.api import main
from capcheck.audit.chain import AuditLog, InMemoryAuditStore
from capcheck.audit.checkpoints import Checkpoints, MemorySink
from capcheck.config import get_settings
from capcheck.ingest.scan import NoScanner
from capcheck.ingest.storage import LocalStore
from capcheck.services import get_checkpoints
from capcheck.store.repo import InMemoryRepository
from tests.helpers import accounts, sign_in

OWNER_URL = os.environ.get("CAPCHECK_TEST_DATABASE_URL")
APP_URL = os.environ.get("CAPCHECK_TEST_APP_DATABASE_URL")
HAVE_DB = bool(OWNER_URL and APP_URL)


@pytest.fixture(scope="session")
def engines():
    if not HAVE_DB:
        pytest.skip("no test database configured")
    from alembic import command
    from alembic.config import Config

    here = os.path.dirname(__file__)
    os.environ["CAPCHECK_MIGRATION_DATABASE_URL"] = OWNER_URL
    cfg = Config(os.path.join(here, "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "..", "capcheck", "db", "migrations"))
    command.upgrade(cfg, "head")
    owner, app = create_engine(OWNER_URL), create_engine(APP_URL)
    yield owner, app
    owner.dispose()
    app.dispose()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPCHECK_JOB_BACKEND", "inline")
    monkeypatch.setenv("CAPCHECK_AI_MODE", "deterministic_only")  # tests never call a model
    monkeypatch.setenv("CAPCHECK_COOKIE_SECURE", "false")  # the test client talks plain http
    (tmp_path / "users.json").write_text(accounts()[1], encoding="utf-8")
    monkeypatch.setenv("CAPCHECK_USERS_FILE", str(tmp_path / "users.json"))
    get_settings.cache_clear()
    main.login_throttle.__init__()
    main.address_throttle.__init__(max_failures=20)
    repo, audit, store = InMemoryRepository(), AuditLog(InMemoryAuditStore()), LocalStore(tmp_path)
    checkpoints = Checkpoints(Ed25519PrivateKey.generate(), MemorySink())
    main.app.dependency_overrides.update({
        get_checkpoints: lambda: checkpoints,
        main.get_repo: lambda: repo, main.get_audit_log: lambda: audit,
        main.get_store: lambda: store, main.get_scanner: lambda: NoScanner(),
    })
    client = TestClient(main.app, headers={"X-Requested-With": "capcheck"})
    yield sign_in(client, "maker.1"), repo, audit, tmp_path
    main.app.dependency_overrides.clear()
    get_settings.cache_clear()
