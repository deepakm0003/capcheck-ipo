"""Shared fixtures. Database tests need CAPCHECK_TEST_DATABASE_URL (owner role) and
CAPCHECK_TEST_APP_DATABASE_URL (app role); scripts/test-db.sh starts a throwaway database."""

import os

import pytest
from sqlalchemy import create_engine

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
