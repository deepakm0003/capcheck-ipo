"""Maker-checker: analyst inputs, submissions, and one decision per submission.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

from capcheck.db.models import Base

revision = "0002"
down_revision = "0001"

TABLES = ("analyst_inputs", "submissions")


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
    # A submission can be decided once; a second approval is rejected by the database itself.
    op.execute("CREATE UNIQUE INDEX uq_approvals_entity_entity_id ON approvals (entity, entity_id)")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capcheck_app') THEN "
        "GRANT SELECT, INSERT ON analyst_inputs, submissions TO capcheck_app; "
        "END IF; END $$;"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_approvals_entity_entity_id")
    Base.metadata.drop_all(op.get_bind(), tables=[Base.metadata.tables[n] for n in reversed(TABLES)])
