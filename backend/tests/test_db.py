"""Database rules, run against a real PostgreSQL.

Set CAPCHECK_TEST_DATABASE_URL (owner role) and CAPCHECK_TEST_APP_DATABASE_URL (app role)
to run; otherwise these tests are skipped. scripts/test-db.sh starts a throwaway database.
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import HAVE_DB

pytestmark = pytest.mark.skipif(not HAVE_DB, reason="no test database configured")


@pytest.fixture
def ipo_id(engines):
    from capcheck.db.models import IPO

    _, app = engines
    new_id = uuid.uuid4()
    with app.begin() as conn:
        conn.execute(insert(IPO).values(id=new_id, issuer_name="Tonbo Imaging India Ltd", board="mainboard",
                                        created_by="analyst-1"))
    return new_id


def _insert_field(conn, ipo_id, **overrides):
    from capcheck.db.models import ExtractedField

    values = dict(id=uuid.uuid4(), ipo_id=ipo_id, field="revenue_from_operations", version=1, value="362.65",
                  unit="INR crore", period="FY26", confidence="GREEN", status="verified",
                  criticality="critical", created_by="system", extractors=["rules", "llm"], checks_failed=[])
    values.update(overrides)
    conn.execute(insert(ExtractedField).values(**values))
    return values["id"]


def test_app_role_can_insert_and_read(engines, ipo_id):
    _, app = engines
    with app.begin() as conn:
        _insert_field(conn, ipo_id)
        assert conn.execute(text("SELECT count(*) FROM extracted_fields WHERE ipo_id = :i"),
                            {"i": ipo_id}).scalar() == 1


@pytest.mark.parametrize("sql", [
    "UPDATE extracted_fields SET value = '999' WHERE ipo_id = :i",
    "DELETE FROM extracted_fields WHERE ipo_id = :i",
])
def test_app_role_cannot_change_evidence(engines, ipo_id, sql):
    _, app = engines
    with app.begin() as conn:
        _insert_field(conn, ipo_id)
    with pytest.raises(DBAPIError), app.begin() as conn:
        conn.execute(text(sql), {"i": ipo_id})


def test_app_role_cannot_truncate(engines):
    _, app = engines
    with pytest.raises(DBAPIError), app.begin() as conn:
        conn.execute(text("TRUNCATE audit_events"))


@pytest.mark.parametrize("sql", [
    "UPDATE extracted_fields SET value = '999' WHERE ipo_id = :i",
    "DELETE FROM extracted_fields WHERE ipo_id = :i",
])
def test_even_owner_is_blocked_by_trigger(engines, ipo_id, sql):
    owner, app = engines
    with app.begin() as conn:
        _insert_field(conn, ipo_id)
    with pytest.raises(DBAPIError, match="append-only"), owner.begin() as conn:
        conn.execute(text(sql), {"i": ipo_id})


def test_correction_is_a_new_version_with_reason(engines, ipo_id):
    _, app = engines
    with app.begin() as conn:
        first = _insert_field(conn, ipo_id, value="852.09")
        _insert_field(conn, ipo_id, value="852.18", version=2, supersedes_id=first,
                      reason="RHP is the primary source", created_by="analyst-1")
    with pytest.raises(IntegrityError), app.begin() as conn:  # version 3 without a reason
        _insert_field(conn, ipo_id, version=3, supersedes_id=first)


def test_maker_cannot_approve_own_work(engines, ipo_id):
    from capcheck.db.models import Approval

    _, app = engines
    with pytest.raises(IntegrityError), app.begin() as conn:
        conn.execute(insert(Approval).values(id=uuid.uuid4(), ipo_id=ipo_id, entity="extracted_field",
                                             entity_id=uuid.uuid4(), maker_id="analyst-1",
                                             checker_id="analyst-1", decision="approved"))


@pytest.mark.parametrize("table", ["submissions", "analyst_inputs"])
def test_review_records_are_append_only(engines, ipo_id, table):
    from capcheck.db.models import AnalystInputs, Submission

    owner, app = engines
    row = (dict(id=uuid.uuid4(), ipo_id=ipo_id, submitted_by="m1", snapshot={}, snapshot_sha256="a" * 64,
                preparers=["m1"]) if table == "submissions"
           else dict(id=uuid.uuid4(), ipo_id=ipo_id, version=1, values={"rating": "A"}, created_by="m1"))
    with app.begin() as conn:
        conn.execute(insert(Submission if table == "submissions" else AnalystInputs).values(**row))
    for engine in (app, owner):
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text(f"DELETE FROM {table} WHERE ipo_id = :i"), {"i": ipo_id})  # noqa: S608  # nosec B608


def test_a_submission_is_decided_once(engines, ipo_id):
    from capcheck.db.models import Approval

    _, app = engines
    sub = uuid.uuid4()
    row = dict(ipo_id=ipo_id, entity="submission", entity_id=sub, maker_id="m1", decision="approved")
    with app.begin() as conn:
        conn.execute(insert(Approval).values(id=uuid.uuid4(), checker_id="c1", **row))
    with pytest.raises(IntegrityError), app.begin() as conn:
        conn.execute(insert(Approval).values(id=uuid.uuid4(), checker_id="c2", **row))


def test_postgres_audit_chain_round_trip(engines):
    from capcheck.audit.chain import AuditLog, verify_chain
    from capcheck.db.audit_store import PostgresAuditStore

    _, app = engines
    log = AuditLog(PostgresAuditStore(app))
    for i in range(3):
        log.record(actor="analyst-1", role="analyst", action="correct_field", entity="extracted_field",
                   entity_id=f"f{i}", before={"value": Decimal("852.09")}, after={"value": Decimal("852.18")},
                   reason="RHP is the primary source", version=2)
    result = verify_chain(log.store.all())
    assert result.ok, result.reason


def test_policy_confirmation_is_once_per_version_and_append_only(engines):
    from capcheck.db.models import PolicyConfirmation

    owner, app = engines
    version = f"policy_test-{uuid.uuid4().hex[:8]}"
    with app.begin() as conn:
        conn.execute(insert(PolicyConfirmation).values(id=uuid.uuid4(), policy_version=version, confirmed_by="c1"))
    with pytest.raises(IntegrityError), app.begin() as conn:  # one confirmation per policy version
        conn.execute(insert(PolicyConfirmation).values(id=uuid.uuid4(), policy_version=version, confirmed_by="c2"))
    for engine in (app, owner):  # never withdrawn, not even by the owner
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text("DELETE FROM policy_confirmations WHERE policy_version = :v"), {"v": version})
