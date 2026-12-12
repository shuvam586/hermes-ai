from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from backend.app.schemas import Discrepancy, ExtractedInvoice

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
    Runs deterministic 3-way audit rules against extracted invoice fields,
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
