"""Alembic environment: runs migrations as the schema owner role."""

import os

from alembic import context
from sqlalchemy import create_engine

from capcheck.db.models import Base

url = os.environ.get("CAPCHECK_MIGRATION_DATABASE_URL") or os.environ["CAPCHECK_DATABASE_URL"]
engine = create_engine(url)

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
