"""SQLAlchemy ORM models mirroring backend/schema.sql (the source of truth for DDL)."""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Index,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.db import Base


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MappingSpec(Base):
    __tablename__ = "mapping_specs"
    __table_args__ = (
        UniqueConstraint("client_id", "header_fingerprint", "version"),
        Index("idx_mapping_specs_active", "client_id", "header_fingerprint", postgresql_where=text("is_active")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    header_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    source_columns: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    spec_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("TRUE"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IngestionBatch(Base):
    __tablename__ = "ingestion_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING_MAPPING', 'DRIFT_QUARANTINED', 'COMPLETED', 'FAILED')",
            name="ingestion_batches_status_check",
        ),
        Index("idx_batches_client_created", "client_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="CASCADE")
    )
    spec_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("mapping_specs.id"))
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    header_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    drift_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    draft_spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    rows_total: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    rows_loaded: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    execution_ms: Mapped[int | None] = mapped_column(Integer)
    compile_ms: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CanonicalPurchaseOrder(Base):
    __tablename__ = "canonical_purchase_orders"
    __table_args__ = (
        UniqueConstraint("client_id", "po_number", "sku"),
        CheckConstraint(
            "status IN ('OPEN', 'PARTIALLY_FULFILLED', 'CLOSED')",
            name="canonical_purchase_orders_status_check",
        ),
        Index("idx_cpo_client_po", "client_id", text("upper(TRIM(BOTH FROM po_number))")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="CASCADE")
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("ingestion_batches.id"))
    po_number: Mapped[str] = mapped_column(Text, nullable=False)
    vendor_name: Mapped[str] = mapped_column(Text, nullable=False)
    sku: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)
    unit_of_measure: Mapped[str | None] = mapped_column(Text, server_default=text("'EA'"))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str | None] = mapped_column(Text, server_default=text("'INR'"))
    expected_delivery_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(Text, server_default=text("'OPEN'"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('AUTO_APPROVED', 'NEEDS_REVIEW', 'APPROVED', 'REJECTED')",
            name="invoices_status_check",
        ),
        Index(
            "idx_invoices_dup_key",
            "client_id",
            text("lower(TRIM(BOTH FROM vendor_name))"),
            text("lower(TRIM(BOTH FROM invoice_number))"),
        ),
        Index("idx_invoices_po", "client_id", text("upper(TRIM(BOTH FROM po_number))")),
        Index("idx_invoices_status_created", "status", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id", ondelete="CASCADE")
    )
    file_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    invoice_number: Mapped[str | None] = mapped_column(Text)
    vendor_name: Mapped[str | None] = mapped_column(Text)
    vendor_tax_id: Mapped[str | None] = mapped_column(Text)
    po_number: Mapped[str | None] = mapped_column(Text)
    invoice_date: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str | None] = mapped_column(Text, server_default=text("'INR'"))
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    tax_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    raw_extraction: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    discrepancies: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    processing_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())

    line_items: Mapped[list["InvoiceLineItem"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", passive_deletes=True
    )


class InvoiceLineItem(Base):
    __tablename__ = "invoice_line_items"
    __table_args__ = (Index("idx_line_items_invoice", "invoice_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="CASCADE")
    )
    sku: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    qty: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    line_total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    invoice: Mapped[Invoice | None] = relationship(back_populates="line_items")


class AuditCorrection(Base):
    __tablename__ = "audit_corrections"
    __table_args__ = (
        Index("idx_audit_corrections_invoice", "invoice_id"),
        CheckConstraint(
            "correction_type IN ('EXTRACTION_ERROR', 'DOCUMENT_ERROR')",
            name="audit_corrections_correction_type_check",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="CASCADE")
    )
    field_path: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    corrected_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    reviewer_note: Mapped[str | None] = mapped_column(Text)
    correction_type: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'EXTRACTION_ERROR'")
    )
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())
