"""Let the application role rename an IPO.

Quick check names an IPO from the RHP's cover once a linked file is downloaded. Only the name
column: every other table keeps SELECT and INSERT only, and the rename is in the audit log.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capcheck_app') THEN "
        "GRANT UPDATE (issuer_name) ON ipos TO capcheck_app; "
        "END IF; END $$;"
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capcheck_app') THEN "
        "REVOKE UPDATE (issuer_name) ON ipos FROM capcheck_app; "
        "END IF; END $$;"
    )
