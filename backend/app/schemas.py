from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from pydantic import BaseModel, Field


# ==============================================================================
# 1. Declarative Transform DSL & Mapping Specs (Steps 1-4)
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
        description="Python strptime format used only when op == 'parse_date' (e.g., '%d-%b-%y').",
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
    matched_spec_id: UUID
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
# 2. PDF Invoice Extraction & 3-Way Reconciliation (Steps 5-6)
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
    ]
    severity: Literal["ERROR", "WARNING"]
    field_path: str
    message: str
    expected_value: str | None = None
    actual_value: str | None = None