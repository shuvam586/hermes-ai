"""Add ingestion_batches.compile_ms and audit_corrections.correction_type

The baseline (0001) applies the current schema.sql, which already has both
columns, so these statements are IF NOT EXISTS and do nothing on a fresh DB.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE ingestion_batches ADD COLUMN IF NOT EXISTS compile_ms NUMERIC(10, 2)")
    op.execute("""
        ALTER TABLE audit_corrections
        ADD COLUMN IF NOT EXISTS correction_type TEXT NOT NULL DEFAULT 'EXTRACTION_ERROR'
            CHECK (correction_type IN ('EXTRACTION_ERROR', 'DOCUMENT_ERROR'))
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE audit_corrections DROP COLUMN IF EXISTS correction_type")
    op.execute("ALTER TABLE ingestion_batches DROP COLUMN IF EXISTS compile_ms")
