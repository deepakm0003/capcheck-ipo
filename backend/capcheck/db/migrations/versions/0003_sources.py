"""Where evidence came from: each source's reading on a conflicting field (so the register can
rank them and suggest one), and the link and download time of each document.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    # IF NOT EXISTS: 0001 builds its tables from the current models, which already have the columns.
    op.execute("ALTER TABLE extracted_fields ADD COLUMN IF NOT EXISTS readings JSONB")
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS source_url VARCHAR(2000)")


def downgrade() -> None:
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS source_url")
    op.execute("ALTER TABLE extracted_fields DROP COLUMN IF EXISTS readings")
