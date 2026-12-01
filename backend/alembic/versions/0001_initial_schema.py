"""Initial ProofDesk 12-table schema with pgvector and full-text indexes.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-01 00:00:00
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

from app.db import models  # noqa: F401
from app.db.base import Base

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        bind.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    Base.metadata.create_all(bind=bind, checkfirst=True)

    if is_pg:
        bind.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_embeddings_hnsw "
                "ON embeddings USING hnsw (embedding vector_cosine_ops)"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(text("DROP INDEX IF EXISTS ix_embeddings_hnsw"))
    Base.metadata.drop_all(bind=bind, checkfirst=True)
