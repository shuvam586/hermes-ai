"""
Invoice reconciliation and what follows from it:

  1. reconcile_invoice: deterministic 2-way match (invoice vs canonical PO, counting
     quantities already billed) in exact Decimal arithmetic.
  2. refresh_po_status: keeps canonical_purchase_orders.status (OPEN /
     PARTIALLY_FULFILLED / CLOSED) in step with approved invoice quantities.
  3. diff_extraction: field-level diff between a raw extraction and the
     operator-corrected invoice, for audit_corrections.
"""
import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import (
    CanonicalPurchaseOrder,
    Discrepancy,
    ExtractedInvoice,
    Invoice,
    InvoiceLineItem,
)


# ==============================================================================
# 1. 2-way reconciliation
# ==============================================================================

MATH_TOLERANCE = Decimal("0.05")
PRICE_VARIANCE_LIMIT = Decimal("0.02")  # 2.0% tolerance
CONFIDENCE_THRESHOLD = Decimal("0.85")


@dataclass
class CanonicalPORecord:
    po_number: str
    vendor_name: str
    sku: str
    ordered_qty: Decimal
    unit_price: Decimal
    currency: str
    status: str  # 'OPEN', 'PARTIALLY_FULFILLED', 'CLOSED'


# Legal-form words that vendors add or drop freely ("Deccan Fasteners Pvt Ltd")
_LEGAL_SUFFIXES = {
    "pvt", "private", "ltd", "limited", "llp", "llc", "plc", "inc", "incorporated",
    "corp", "corporation", "co", "company", "gmbh", "sa", "ag", "the",
}


def vendor_tokens(name: str | None) -> list[str]:
    """Lower-case words without accents, punctuation or legal-form suffixes."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", text.replace("&", " and "))
    return [w for w in words if w not in _LEGAL_SUFFIXES]


def vendor_matches(invoice_vendor: str | None, po_vendor: str | None) -> bool:
    """
    Whether two vendor names plausibly name the same company. Names on invoices
    legitimately differ from the ERP's ("Southern Bearings Corp" vs "Southern
    Bearings", "Kaveri Packaging Solutions" vs "Kaveri Packaging"), so this accepts:
    equal after normalising; one name's words all inside the other's (at least two
    words, so a lone "Steel" doesn't match every steel supplier); or a near-identical
    spelling (an OCR slip).
    """
    a, b = vendor_tokens(invoice_vendor), vendor_tokens(po_vendor)
    if not a or not b:
        return True  # nothing to compare; a missing vendor is flagged elsewhere
    if a == b:
        return True
    small, large = sorted((set(a), set(b)), key=len)
    if len(small) >= 2 and small <= large:
        return True
    return SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= 0.9


def _norm(val: str | None) -> str:
    return (val or "").strip().upper()


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def reconcile_invoice(
    invoice: ExtractedInvoice,
    po_rows: list[CanonicalPORecord],
    previously_billed_qty_by_sku: dict[str, Decimal],
    is_duplicate_invoice: bool = False,
) -> tuple[str, list[Discrepancy]]:
    """
    Runs deterministic 2-way audit rules against extracted invoice fields,
    canonical Purchase Orders, and prior billed quantities for split shipments.
    Returns (status, discrepancies) where status is 'AUTO_APPROVED' or 'NEEDS_REVIEW'.
    """
    discrepancies: list[Discrepancy] = []

    # 1. Confidence & Required Field Checks
    if Decimal(str(invoice.extraction_confidence)) < CONFIDENCE_THRESHOLD:
        discrepancies.append(
            Discrepancy(
                code="LOW_CONFIDENCE",
                severity="WARNING",
                field_path="extraction_confidence",
                message=f"Extraction confidence ({invoice.extraction_confidence:.2f}) is below threshold (0.85).",
                expected_value=">= 0.85",
                actual_value=str(invoice.extraction_confidence),
            )
        )

    for req_field in ("invoice_number", "vendor_name", "total_amount"):
        if getattr(invoice, req_field) is None or str(getattr(invoice, req_field)).strip() == "":
            discrepancies.append(
                Discrepancy(
                    code="MISSING_REQUIRED_FIELD",
                    severity="ERROR",
                    field_path=req_field,
                    message=f"Required invoice field '{req_field}' is missing.",
                )
            )

    # 2. Duplicate Invoice Check
    if is_duplicate_invoice:
        discrepancies.append(
            Discrepancy(
                code="DUPLICATE_INVOICE",
                severity="ERROR",
                field_path="invoice_number",
                message=f"Duplicate invoice '{invoice.invoice_number}' already exists for vendor '{invoice.vendor_name}'.",
                actual_value=invoice.invoice_number,
            )
        )

    # 3. Line-Item & Header Arithmetic Checks
    computed_subtotal = Decimal("0.00")
    for idx, item in enumerate(invoice.line_items):
        if item.qty is not None and item.unit_price is not None and item.line_total is not None:
            expected_line = _q2(item.qty * item.unit_price)
            if abs(expected_line - item.line_total) > MATH_TOLERANCE:
                discrepancies.append(
                    Discrepancy(
                        code="MATH_MISMATCH",
                        severity="ERROR",
                        field_path=f"line_items[{idx}].line_total",
                        message=f"Line {idx + 1} total ({item.line_total}) does not match qty * unit_price ({expected_line}).",
                        expected_value=str(expected_line),
                        actual_value=str(item.line_total),
                    )
                )
        if item.line_total is not None:
            computed_subtotal += item.line_total

    if invoice.line_items and invoice.subtotal is not None:
        if abs(computed_subtotal - invoice.subtotal) > MATH_TOLERANCE:
            discrepancies.append(
                Discrepancy(
                    code="MATH_MISMATCH",
                    severity="ERROR",
                    field_path="subtotal",
                    message=f"Sum of line items ({computed_subtotal}) differs from invoice subtotal ({invoice.subtotal}).",
                    expected_value=str(computed_subtotal),
                    actual_value=str(invoice.subtotal),
                )
            )

    if invoice.subtotal is not None and invoice.tax_amount is not None and invoice.total_amount is not None:
        expected_total = _q2(invoice.subtotal + invoice.tax_amount)
        if abs(expected_total - invoice.total_amount) > MATH_TOLERANCE:
            discrepancies.append(
                Discrepancy(
                    code="MATH_MISMATCH",
                    severity="ERROR",
                    field_path="total_amount",
                    message=f"Subtotal + tax ({expected_total}) does not match invoice total ({invoice.total_amount}).",
                    expected_value=str(expected_total),
                    actual_value=str(invoice.total_amount),
                )
            )

    # 4. PO Existence & Status Checks
    if not invoice.po_number or not po_rows:
        discrepancies.append(
            Discrepancy(
                code="PO_NOT_FOUND",
                severity="ERROR",
                field_path="po_number",
                message=f"Purchase Order '{invoice.po_number or 'MISSING'}' not found in canonical PO table.",
                actual_value=invoice.po_number,
            )
        )
        return "NEEDS_REVIEW", discrepancies

    if all(_norm(r.status) == "CLOSED" for r in po_rows):
        discrepancies.append(
            Discrepancy(
                code="PO_CLOSED",
                severity="ERROR",
                field_path="po_number",
                message=f"Purchase Order '{invoice.po_number}' is already CLOSED.",
                expected_value="OPEN or PARTIALLY_FULFILLED",
                actual_value="CLOSED",
            )
        )

    po_vendors = sorted({r.vendor_name for r in po_rows if r.vendor_name})
    if invoice.vendor_name and po_vendors and not any(vendor_matches(invoice.vendor_name, v) for v in po_vendors):
        discrepancies.append(
            Discrepancy(
                code="VENDOR_MISMATCH",
                severity="ERROR",
                field_path="vendor_name",
                message=f"Invoice vendor '{invoice.vendor_name}' doesn't match the PO's vendor ({', '.join(po_vendors)}).",
                expected_value=", ".join(po_vendors),
                actual_value=invoice.vendor_name,
            )
        )

    po_currencies = {_norm(r.currency) for r in po_rows if r.currency}
    if invoice.currency and po_currencies and _norm(invoice.currency) not in po_currencies:
        discrepancies.append(
            Discrepancy(
                code="CURRENCY_MISMATCH",
                severity="ERROR",
                field_path="currency",
                message=f"Invoice currency ({invoice.currency}) differs from the PO's ({', '.join(sorted(po_currencies))}); prices can't be compared.",
                expected_value=", ".join(sorted(po_currencies)),
                actual_value=invoice.currency,
            )
        )

    # An invoice against a real PO with nothing to check against it must not pass
    if not invoice.line_items:
        discrepancies.append(
            Discrepancy(
                code="MISSING_REQUIRED_FIELD",
                severity="ERROR",
                field_path="line_items",
                message="No line items were read from the invoice, so nothing could be checked against the PO.",
            )
        )

    # 5. Line-by-Line SKU, Price Variance & Cumulative Quantity Checks
    po_by_sku = {_norm(r.sku): r for r in po_rows}

    for idx, item in enumerate(invoice.line_items):
        sku_key = _norm(item.sku)
        po_line = po_by_sku.get(sku_key)

        if po_line is None:
            discrepancies.append(
                Discrepancy(
                    code="UNKNOWN_SKU",
                    severity="ERROR",
                    field_path=f"line_items[{idx}].sku",
                    message=f"SKU '{item.sku}' is not listed on PO '{invoice.po_number}'.",
                    expected_value=", ".join(sorted(po_by_sku.keys())),
                    actual_value=item.sku,
                )
            )
            continue

        # A matched line must carry both numbers, or its price and quantity go unchecked
        for name in ("qty", "unit_price"):
            if getattr(item, name) is None:
                discrepancies.append(
                    Discrepancy(
                        code="MISSING_REQUIRED_FIELD",
                        severity="ERROR",
                        field_path=f"line_items[{idx}].{name}",
                        message=f"Line {idx + 1} (SKU '{item.sku}') has no {name.replace('_', ' ')}.",
                    )
                )

        # Price Variance (> 2% over PO unit price)
        if item.unit_price is not None and po_line.unit_price > Decimal("0"):
            variance_pct = (item.unit_price - po_line.unit_price) / po_line.unit_price
            if variance_pct > PRICE_VARIANCE_LIMIT:
                pct_display = (variance_pct * Decimal("100")).quantize(Decimal("0.01"))
                discrepancies.append(
                    Discrepancy(
                        code="PRICE_VARIANCE",
                        severity="ERROR",
                        field_path=f"line_items[{idx}].unit_price",
                        message=f"Unit price ({item.unit_price}) exceeds PO price ({po_line.unit_price}) by {pct_display}% (limit 2.0%).",
                        expected_value=str(po_line.unit_price),
                        actual_value=str(item.unit_price),
                    )
                )

        # Cumulative Quantity Overbill Check (supports split-shipment invoices)
        if item.qty is not None:
            prior_qty = previously_billed_qty_by_sku.get(sku_key, Decimal("0"))
            cumulative_qty = prior_qty + item.qty
            if cumulative_qty > po_line.ordered_qty:
                discrepancies.append(
                    Discrepancy(
                        code="QTY_OVERBILL",
                        severity="ERROR",
                        field_path=f"line_items[{idx}].qty",
                        message=(
                            f"Cumulative billed qty ({cumulative_qty} = {prior_qty} prior + {item.qty} current) "
                            f"exceeds PO ordered qty ({po_line.ordered_qty}) for SKU '{item.sku}'."
                        ),
                        expected_value=f"<= {po_line.ordered_qty}",
                        actual_value=str(cumulative_qty),
                    )
                )

    status = "AUTO_APPROVED" if len(discrepancies) == 0 else "NEEDS_REVIEW"
    return status, discrepancies


def po_line_status(ordered_qty: Decimal, billed_qty: Decimal) -> str:
    """
    Status of one PO line from the quantity billed on approved invoices.
    CLOSED once fully billed (or over-billed through an operator override),
    PARTIALLY_FULFILLED while some but not all is billed, OPEN otherwise.
    """
    if billed_qty <= 0:
        return "OPEN"
    if billed_qty >= ordered_qty:
        return "CLOSED"
    return "PARTIALLY_FULFILLED"


# ==============================================================================
# 2. PO line status from approved invoice quantities
# ==============================================================================

BILLED_STATUSES = ("AUTO_APPROVED", "APPROVED")


def _key(value):
    return func.upper(func.trim(value))


async def refresh_po_status(db: AsyncSession, client_id: UUID, po_numbers: Iterable[str | None]) -> int:
    """
    Recomputes the status of every line on the given POs from the quantities
    billed on approved invoices. Call after the invoice and line-item changes
    are flushed. Returns the number of PO lines whose status changed.
    """
    keys = sorted({p.strip().upper() for p in po_numbers if p and p.strip()})
    if not keys:
        return 0

    po_lines = (
        await db.execute(
            select(CanonicalPurchaseOrder).where(
                CanonicalPurchaseOrder.client_id == client_id,
                _key(CanonicalPurchaseOrder.po_number).in_(keys),
            )
        )
    ).scalars().all()
    if not po_lines:
        return 0

    po_key = _key(Invoice.po_number).label("po_key")
    sku_key = _key(InvoiceLineItem.sku).label("sku_key")
    billed_rows = await db.execute(
        select(po_key, sku_key, func.coalesce(func.sum(InvoiceLineItem.qty), 0).label("billed"))
        .join(Invoice, Invoice.id == InvoiceLineItem.invoice_id)
        .where(
            Invoice.client_id == client_id,
            Invoice.status.in_(BILLED_STATUSES),
            _key(Invoice.po_number).in_(keys),
        )
        .group_by(po_key, sku_key)
    )
    billed = {(r.po_key, r.sku_key): Decimal(r.billed) for r in billed_rows}

    changed = 0
    for line in po_lines:
        qty = billed.get((line.po_number.strip().upper(), line.sku.strip().upper()), Decimal("0"))
        status = po_line_status(Decimal(line.ordered_qty), qty)
        if line.status != status:
            line.status = status
            line.updated_at = func.now()
            changed += 1
    return changed


# ==============================================================================
# 3. Operator corrections: field-level diff
# ==============================================================================

HEADER_FIELDS = (
    "invoice_number",
    "vendor_name",
    "vendor_tax_id",
    "po_number",
    "invoice_date",
    "currency",
    "subtotal",
    "tax_amount",
    "total_amount",
)
LINE_FIELDS = ("sku", "description", "qty", "unit_price", "line_total")
NUMERIC_FIELDS = {"subtotal", "tax_amount", "total_amount", "qty", "unit_price", "line_total"}


@dataclass
class FieldCorrection:
    field_path: str
    extracted_value: Any
    corrected_value: Any


def as_dict(value: Any) -> dict[str, Any]:
    """JSONB may arrive as a dict or as a JSON string depending on the driver codec."""
    if isinstance(value, str):
        return json.loads(value)
    return dict(value or {})


def _norm_field(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in NUMERIC_FIELDS:
        try:
            return Decimal(str(value)).normalize()
        except InvalidOperation:
            return str(value).strip()
    text = str(value).strip()
    return text or None


def _differs(name: str, a: Any, b: Any) -> bool:
    return _norm_field(name, a) != _norm_field(name, b)


def diff_extraction(raw: dict[str, Any], corrected: dict[str, Any]) -> list[FieldCorrection]:
    """
    Compares header fields and line items position by position. Numbers compare by
    value ("145000" equals "145000.00"), text ignores surrounding whitespace.
    A line present on only one side is recorded as a whole-line correction.
    """
    out: list[FieldCorrection] = []

    for name in HEADER_FIELDS:
        if _differs(name, raw.get(name), corrected.get(name)):
            out.append(FieldCorrection(name, raw.get(name), corrected.get(name)))

    raw_lines = raw.get("line_items") or []
    corr_lines = corrected.get("line_items") or []
    for idx in range(max(len(raw_lines), len(corr_lines))):
        r = raw_lines[idx] if idx < len(raw_lines) else None
        c = corr_lines[idx] if idx < len(corr_lines) else None
        if r is None or c is None:
            out.append(FieldCorrection(f"line_items[{idx}]", r, c))
            continue
        for name in LINE_FIELDS:
            if _differs(name, r.get(name), c.get(name)):
                out.append(FieldCorrection(f"line_items[{idx}].{name}", r.get(name), c.get(name)))

    return out


EXTRACTION_ERROR = "EXTRACTION_ERROR"
DOCUMENT_ERROR = "DOCUMENT_ERROR"


def classify_corrections(
    corrections: list[FieldCorrection], document_error_fields: list[str]
) -> tuple[list[tuple[FieldCorrection, str]], list[str]]:
    """
    Tags each correction EXTRACTION_ERROR (the model misread the PDF) or
    DOCUMENT_ERROR (the PDF itself was wrong, e.g. vendor arithmetic), from the
    field paths the operator marked. A marked path covers itself and anything
    beneath it, so "line_items[0]" marks every field of that line.
    Returns (tagged corrections, marked paths that matched no correction).
    """
    marked = [p.strip() for p in document_error_fields if p.strip()]

    def is_marked(path: str) -> bool:
        return any(path == m or path.startswith(m + ".") for m in marked)

    tagged = [(c, DOCUMENT_ERROR if is_marked(c.field_path) else EXTRACTION_ERROR) for c in corrections]
    unmatched = [
        m for m in marked
        if not any(c.field_path == m or c.field_path.startswith(m + ".") for c in corrections)
    ]
    return tagged, unmatched
