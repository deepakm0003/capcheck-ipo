"""Policy confirmation by a checker (one append-only row per policy version), and the
`monitoring` compliance status for rules with nothing to test before listing.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

from capcheck.db.models import Base

revision = "0004"
down_revision = "0003"

TABLES = ("policy_confirmations",)
STATUSES = "('pass', 'fail', 'conditional', 'manual_review', 'monitoring')"


def upgrade() -> None:
    Base.metadata.create_all(op.get_bind(), tables=[Base.metadata.tables[n] for n in TABLES])
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_no_mutation BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION capcheck_block_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION capcheck_block_mutation()"
        )
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capcheck_app') THEN "
        "GRANT SELECT, INSERT ON policy_confirmations TO capcheck_app; "
        "END IF; END $$;"
    )
    op.execute("ALTER TABLE compliance_tests DROP CONSTRAINT IF EXISTS ck_compliance_tests_status")
    op.execute(f"ALTER TABLE compliance_tests ADD CONSTRAINT ck_compliance_tests_status CHECK (status IN {STATUSES})")


def downgrade() -> None:
    op.execute("ALTER TABLE compliance_tests DROP CONSTRAINT IF EXISTS ck_compliance_tests_status")
    op.execute("ALTER TABLE compliance_tests ADD CONSTRAINT ck_compliance_tests_status "
               "CHECK (status IN ('pass', 'fail', 'conditional', 'manual_review'))")
    Base.metadata.drop_all(op.get_bind(), tables=[Base.metadata.tables[n] for n in reversed(TABLES)])
