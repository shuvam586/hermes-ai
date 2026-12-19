"""
SQLAlchemy ORM models (mirroring backend/schema.sql, the source of truth for DDL)
next to the Pydantic models: the mapping DSL, extraction results, and request bodies.
"""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID as PyUUID

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.config import Base


# ==============================================================================
# 1. ORM tables
# ==============================================================================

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
            "status IN ('QUEUED', 'PROCESSING', 'PENDING_MAPPING', 'DRIFT_QUARANTINED', 'COMPLETED', 'FAILED')",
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
    header_fingerprint: Mapped[str | None] = mapped_column(Text)  # NULL until the file is profiled
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)  # why a FAILED batch failed
    dropped_rows: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)  # sample of rows a load dropped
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
            "status IN ('QUEUED', 'PROCESSING', 'AUTO_APPROVED', 'NEEDS_REVIEW', 'APPROVED', 'REJECTED', 'FAILED')",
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
    raw_extraction: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # NULL until extracted
    error: Mapped[str | None] = mapped_column(Text)  # why a FAILED invoice failed
    extraction_mode: Mapped[str | None] = mapped_column(Text)  # TEXT | VISION | OCR; NULL until extracted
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
    # Position on the invoice (0-based). Corrections compare lines by position,
    # so reads order by this. NULL on rows created before the column existed.
    line_no: Mapped[int | None] = mapped_column(Integer)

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




# ==============================================================================
# 2. Declarative transform DSL, mapping specs and file profiles
# ==============================================================================

TransformOpName = Literal[
    "trim",
    "uppercase",
    "strip_currency",
    "remove_commas",
    "to_decimal",
    "multiply",
    "parse_date",
]

CanonicalPOField = Literal[
    "po_number",
    "vendor_name",
    "sku",
    "description",
    "ordered_qty",
    "unit_of_measure",
    "unit_price",
    "currency",
    "expected_delivery_date",
]


class TransformOp(BaseModel):
    op: TransformOpName
    factor: float | None = Field(
        default=None,
        description="Multiplier used only when op == 'multiply' (e.g., 0.001 for grams to KG).",
    )
    format: str | None = Field(
        default=None,
        description=(
            "Python strptime format used only when op == 'parse_date' (e.g., '%d-%b-%y'). "
            "If the values mix formats, list each separated by '|' (e.g., '%d-%b-%y|%d/%m/%Y'); the first that parses wins."
        ),
    )


class ColumnMapping(BaseModel):
    target_field: CanonicalPOField
    source_col: str | None = Field(
        default=None,
        description="Exact raw source column header, or null if using constant_value.",
    )
    transforms: list[TransformOp] = Field(default_factory=list)
    constant_value: str | None = Field(
        default=None,
        description="Static fallback/default value when no source column exists (e.g., 'INR' or 'EA').",
    )
    confidence: float = Field(ge=0.0, le=1.0)


class MappingSpecPayload(BaseModel):
    column_mappings: list[ColumnMapping]
    notes: str | None = None

    @field_validator("column_mappings")
    @classmethod
    def _one_mapping_per_field(cls, mappings: list[ColumnMapping]) -> list[ColumnMapping]:
        # Two mappings for one field can't both become that column; the first wins
        seen: set[str] = set()
        return [m for m in mappings if not (m.target_field in seen or seen.add(m.target_field))]


class ColumnProfile(BaseModel):
    column_name: str
    inferred_dtype: Literal["numeric_like", "date_like", "string", "mixed"]
    null_pct: float = Field(ge=0.0, le=1.0)
    unique_count: int
    sample_values: list[str]


class FileProfile(BaseModel):
    header_row_index: int
    header_fingerprint: str
    row_count: int
    columns: list[ColumnProfile]


class DriftReport(BaseModel):
    drift_type: Literal["STRUCTURAL", "SEMANTIC"]
    matched_spec_id: PyUUID
    matched_spec_version: int
    jaccard_similarity: float | None = None
    missing_columns: list[str] = Field(default_factory=list)
    new_columns: list[str] = Field(default_factory=list)
    rename_candidates: dict[str, str] = Field(
        default_factory=dict,
        description="Missing column -> closest new column by name (difflib hint).",
    )
    failing_fields: dict[str, Any] = Field(default_factory=dict)


# ==============================================================================
# 3. PDF invoice extraction and 3-way reconciliation
# ==============================================================================

class ExtractedLineItem(BaseModel):
    sku: str | None = None
    description: str | None = None
    qty: Decimal | None = None
    unit_price: Decimal | None = None
    line_total: Decimal | None = None


class ExtractedInvoice(BaseModel):
    invoice_number: str | None = None
    vendor_name: str | None = None
    vendor_tax_id: str | None = None
    po_number: str | None = None
    invoice_date: date | None = None
    currency: str = "INR"
    subtotal: Decimal | None = None
    tax_amount: Decimal | None = None
    total_amount: Decimal | None = None
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    extraction_confidence: float = Field(ge=0.0, le=1.0)


class Discrepancy(BaseModel):
    code: Literal[
        "LOW_CONFIDENCE",
        "MISSING_REQUIRED_FIELD",
        "DUPLICATE_INVOICE",
        "MATH_MISMATCH",
        "PO_NOT_FOUND",
        "PO_CLOSED",
        "UNKNOWN_SKU",
        "PRICE_VARIANCE",
        "QTY_OVERBILL",
        "CURRENCY_MISMATCH",
        "VENDOR_MISMATCH",
        "PAGES_SKIPPED",
    ]
    severity: Literal["ERROR", "WARNING"]
    field_path: str
    message: str
    expected_value: str | None = None
    actual_value: str | None = None


# ==============================================================================
# 4. API request bodies
# ==============================================================================

class CreateClientRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class SpecRequest(BaseModel):
    """Body of /onboarding/specs/preview and /onboarding/specs/approve."""

    batch_id: PyUUID
    spec_payload: MappingSpecPayload


class ResolveInvoiceRequest(BaseModel):
    decision: str  # 'APPROVED' or 'REJECTED'
    corrected_data: ExtractedInvoice
    reviewer_note: str | None = None
    # Field paths (e.g. "total_amount", "line_items[0].line_total") whose correction
    # fixes an error printed on the document itself, not a misread. These don't
    # count against extraction accuracy.
    document_error_fields: list[str] = []
