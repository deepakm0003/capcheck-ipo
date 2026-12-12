"""Initial schema with append-only evidence and audit tables.

Revision ID: 0001
Revises:
"""

from alembic import op

from capcheck.db.models import Base

revision = "0001"
down_revision = None

# Frozen: later migrations add their own tables, so this one never changes with the models.
TABLES = ("ipos", "documents", "extracted_fields", "calculated_metrics", "compliance_tests", "conflict_decisions",
          "ic_note_sections", "approvals", "extraction_jobs", "audit_events", "audit_checkpoints")
APPEND_ONLY_TABLES = ("documents", "extracted_fields", "calculated_metrics", "compliance_tests",
                      "conflict_decisions", "ic_note_sections", "approvals", "audit_events", "audit_checkpoints")

BLOCK_FUNCTION = """
CREATE OR REPLACE FUNCTION capcheck_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'append-only table %: % is not allowed; insert a new version instead',
        TG_TABLE_NAME, TG_OP USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    Base.metadata.create_all(op.get_bind(), tables=[Base.metadata.tables[n] for n in TABLES])
    op.execute(BLOCK_FUNCTION)
    for table in APPEND_ONLY_TABLES:
        # Row triggers stop UPDATE and DELETE; TRUNCATE needs its own statement trigger.
        op.execute(
            f"CREATE TRIGGER {table}_no_mutation BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION capcheck_block_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION capcheck_block_mutation()"
        )
    # Belt and braces: the application role never gets these privileges.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capcheck_app') THEN "
        "REVOKE UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM capcheck_app; "
        "GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO capcheck_app; "
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO capcheck_app; "
        "GRANT UPDATE ON extraction_jobs TO capcheck_app; "  # job status only; never evidence
        "END IF; END $$;"
    )


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind(), tables=[Base.metadata.tables[n] for n in TABLES])
    op.execute("DROP FUNCTION IF EXISTS capcheck_block_mutation()")
