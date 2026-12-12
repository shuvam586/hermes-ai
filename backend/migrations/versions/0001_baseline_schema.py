"""Baseline: tables, indexes and RLS from backend/schema.sql

Every statement in schema.sql is IF NOT EXISTS / idempotent, so this revision
creates a fresh database and is a no-op on one built by hand from schema.sql.

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA_SQL = Path(__file__).resolve().parents[2] / "schema.sql"


def upgrade() -> None:
    op.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
    # Alembic's own bookkeeping table lives in `public`; keep it closed to client keys too
    op.execute("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in (
        "audit_corrections",
        "invoice_line_items",
        "invoices",
        "canonical_purchase_orders",
        "ingestion_batches",
        "mapping_specs",
        "clients",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
