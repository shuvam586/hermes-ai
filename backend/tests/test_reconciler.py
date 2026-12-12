from datetime import date
from decimal import Decimal
from backend.app.reconciler import CanonicalPORecord, reconcile_invoice
from backend.app.schemas import ExtractedInvoice, ExtractedLineItem


def test_reconciler_auto_approves_valid_split_shipment():
    po_rows = [
        CanonicalPORecord(
            po_number="PO-1001",
            vendor_name="Bharat Steel Works",
            sku="SKU-99",
            ordered_qty=Decimal("100.000"),
            unit_price=Decimal("500.00"),
            currency="INR",
            status="PARTIALLY_FULFILLED",
        )
    ]
    # 60 units already billed on an earlier invoice; billing the remaining 40 units now
    invoice = ExtractedInvoice(
        invoice_number="INV-2026-088",
        vendor_name="Bharat Steel Works",
        po_number="PO-1001",
        invoice_date=date(2026, 12, 12),
        currency="INR",
        subtotal=Decimal("20000.00"),
        tax_amount=Decimal("3600.00"),
        total_amount=Decimal("23600.00"),
        extraction_confidence=0.96,
        line_items=[
            ExtractedLineItem(
                sku="SKU-99",
                description="Cold Rolled Steel Coil",
                qty=Decimal("40.000"),
                unit_price=Decimal("500.00"),
                line_total=Decimal("20000.00"),
            )
        ],
    )

    status, discrepancies = reconcile_invoice(
        invoice=invoice,
        po_rows=po_rows,
        previously_billed_qty_by_sku={"SKU-99": Decimal("60.000")},
    )
    assert status == "AUTO_APPROVED"
    assert discrepancies == []


def test_reconciler_catches_price_variance_math_and_overbill():
    po_rows = [
        CanonicalPORecord(
            po_number="PO-1001",
            vendor_name="Bharat Steel Works",
            sku="SKU-99",
            ordered_qty=Decimal("100.000"),
            unit_price=Decimal("500.00"),
            currency="INR",
            status="OPEN",
        )
    ]
    invoice = ExtractedInvoice(
        invoice_number="INV-2026-089",
        vendor_name="Bharat Steel Works",
        po_number="PO-1001",
        invoice_date=date(2026, 12, 12),
        subtotal=Decimal("25000.00"),
        tax_amount=Decimal("4500.00"),
        total_amount=Decimal("30000.00"),  # Math mismatch: 25000 + 4500 != 30000
        extraction_confidence=0.94,
        line_items=[
            ExtractedLineItem(
                sku="SKU-99",
                qty=Decimal("50.000"),          # 60 prior + 50 current = 110 > 100 (QTY_OVERBILL)
                unit_price=Decimal("550.00"),   # +10% over 500.00 (PRICE_VARIANCE)
                line_total=Decimal("25000.00"), # 50 * 550 = 27500 != 25000 (MATH_MISMATCH)
            )
        ],
    )

    status, discrepancies = reconcile_invoice(
        invoice=invoice,
        po_rows=po_rows,
        previously_billed_qty_by_sku={"SKU-99": Decimal("60.000")},
    )
    codes = {d.code for d in discrepancies}
    assert status == "NEEDS_REVIEW"
    assert {"MATH_MISMATCH", "PRICE_VARIANCE", "QTY_OVERBILL"}.issubset(codes)

def test_po_line_status_transitions():
    from backend.app.reconciler import po_line_status

    assert po_line_status(Decimal("100"), Decimal("0")) == "OPEN"
    assert po_line_status(Decimal("100"), Decimal("60")) == "PARTIALLY_FULFILLED"
    assert po_line_status(Decimal("100"), Decimal("100.000")) == "CLOSED"
    assert po_line_status(Decimal("100"), Decimal("120")) == "CLOSED"  # operator-approved overbill
    assert po_line_status(Decimal("0.075"), Decimal("0.074")) == "PARTIALLY_FULFILLED"
