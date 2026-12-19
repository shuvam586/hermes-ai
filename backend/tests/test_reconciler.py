from datetime import date
from decimal import Decimal

import pytest

from backend.app.models import ExtractedInvoice, ExtractedLineItem
from backend.app.reconciler import (
    DOCUMENT_ERROR,
    EXTRACTION_ERROR,
    CanonicalPORecord,
    as_dict,
    classify_corrections,
    diff_extraction,
    po_line_status,
    reconcile_invoice,
    vendor_matches,
)


# ---------------------------------------------------------------- 3-way reconciliation and PO status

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
    assert po_line_status(Decimal("100"), Decimal("0")) == "OPEN"
    assert po_line_status(Decimal("100"), Decimal("60")) == "PARTIALLY_FULFILLED"
    assert po_line_status(Decimal("100"), Decimal("100.000")) == "CLOSED"
    assert po_line_status(Decimal("100"), Decimal("120")) == "CLOSED"  # operator-approved overbill
    assert po_line_status(Decimal("0.075"), Decimal("0.074")) == "PARTIALLY_FULFILLED"


def _po(currency="INR"):
    return [CanonicalPORecord(po_number="PO-7", vendor_name="Acme", sku="SKU-1", ordered_qty=Decimal("10"),
                              unit_price=Decimal("100.00"), currency=currency, status="OPEN")]


def _inv(lines, currency="INR"):
    subtotal = sum((li.line_total or Decimal("0")) for li in lines) if lines else Decimal("100.00")
    return ExtractedInvoice(invoice_number="A-1", vendor_name="Acme", po_number="PO-7", currency=currency,
                            subtotal=subtotal, tax_amount=Decimal("0.00"), total_amount=subtotal,
                            extraction_confidence=0.95, line_items=lines)


def _line(qty="5", price="100.00", total="500.00"):
    return ExtractedLineItem(sku="SKU-1", description="Widget", qty=qty and Decimal(qty),
                             unit_price=price and Decimal(price), line_total=total and Decimal(total))


def test_clean_invoice_still_auto_approves():
    assert reconcile_invoice(_inv([_line()]), _po(), {})[0] == "AUTO_APPROVED"


def test_currency_other_than_the_pos_needs_review():
    status, found = reconcile_invoice(_inv([_line()], currency="USD"), _po(), {})
    assert status == "NEEDS_REVIEW" and [d.code for d in found] == ["CURRENCY_MISMATCH"]


def test_invoice_with_no_line_items_needs_review():
    status, found = reconcile_invoice(_inv([]), _po(), {})
    assert status == "NEEDS_REVIEW"
    assert [(d.code, d.field_path) for d in found] == [("MISSING_REQUIRED_FIELD", "line_items")]


def test_matched_line_missing_qty_or_price_needs_review():
    status, found = reconcile_invoice(_inv([_line(qty=None, price=None, total="500.00")]), _po(), {})
    assert status == "NEEDS_REVIEW"
    assert {(d.code, d.field_path) for d in found} == {
        ("MISSING_REQUIRED_FIELD", "line_items[0].qty"), ("MISSING_REQUIRED_FIELD", "line_items[0].unit_price")}


@pytest.mark.parametrize("invoice_vendor, po_vendor", [
    # Every variant in the benchmark data, plus common ones
    ("Deccan Fasteners Pvt Ltd", "Deccan Fasteners"),
    ("Kaveri Packaging Solutions", "Kaveri Packaging"),
    ("Societe Godavari Paints", "Société Godavari Paints"),
    ("Southern Bearings Corp", "Southern Bearings"),
    ("APEX POLYMERS LIMITED", "Apex Polymers Ltd"),
    ("Bharat Steel Works.", "Bharat Steel Works"),
    ("Narmada Pumpz", "Narmada Pumps"),            # OCR slip
    ("Tata Steel & Power", "Tata Steel and Power"),
])
def test_vendor_variants_match(invoice_vendor, po_vendor):
    assert vendor_matches(invoice_vendor, po_vendor)


@pytest.mark.parametrize("invoice_vendor, po_vendor", [
    ("Rogue Suppliers Inc", "Southern Bearings"),
    ("Steel Corp", "Bharat Steel Works"),            # one shared word isn't enough
    ("Deccan Paints", "Deccan Fasteners"),
])
def test_different_vendors_do_not_match(invoice_vendor, po_vendor):
    assert not vendor_matches(invoice_vendor, po_vendor)


def test_invoice_from_another_vendor_needs_review():
    inv = _inv([_line()])
    inv.vendor_name = "Rogue Suppliers Inc"
    status, found = reconcile_invoice(inv, _po(), {})
    assert status == "NEEDS_REVIEW" and [d.code for d in found] == ["VENDOR_MISMATCH"]


# ---------------------------------------------------------------- operator corrections

RAW = {
    "invoice_number": "INV-1",
    "vendor_name": "Apex Polymers",
    "po_number": "PO-1001",
    "invoice_date": "2026-11-14",
    "currency": "INR",
    "subtotal": "1000.00",
    "tax_amount": "180.00",
    "total_amount": "1180.00",
    "line_items": [
        {"sku": "SKU-1", "description": "Resin", "qty": "10.000", "unit_price": "100.00", "line_total": "1000.00"},
    ],
}


def _copy() -> dict:
    return as_dict(RAW) | {"line_items": [dict(li) for li in RAW["line_items"]]}


def test_no_changes_means_no_corrections_even_if_number_format_differs():
    corrected = _copy()
    corrected["subtotal"] = "1000"
    corrected["line_items"][0]["qty"] = "10"
    corrected["vendor_name"] = " Apex Polymers "
    assert diff_extraction(RAW, corrected) == []


def test_header_and_line_item_field_changes_are_logged_with_paths():
    corrected = _copy()
    corrected["total_amount"] = "1190.00"
    corrected["line_items"][0]["unit_price"] = "101.00"
    paths = {c.field_path: (c.extracted_value, c.corrected_value) for c in diff_extraction(RAW, corrected)}
    assert paths == {
        "total_amount": ("1180.00", "1190.00"),
        "line_items[0].unit_price": ("100.00", "101.00"),
    }


def test_added_and_removed_lines_are_whole_line_corrections():
    added = _copy()
    new_line = {"sku": "SKU-2", "description": None, "qty": "1", "unit_price": "5", "line_total": "5"}
    added["line_items"].append(new_line)
    [c] = diff_extraction(RAW, added)
    assert c.field_path == "line_items[1]"
    assert c.extracted_value is None and c.corrected_value == new_line

    removed = _copy()
    removed["line_items"] = []
    [c] = diff_extraction(RAW, removed)
    assert c.field_path == "line_items[0]"
    assert c.corrected_value is None


def test_as_dict_accepts_json_string():
    assert as_dict('{"a": 1}') == {"a": 1}


def test_classify_marks_document_errors_including_whole_lines():
    corrected = _copy()
    corrected["total_amount"] = "1190.00"
    corrected["line_items"][0]["line_total"] = "999.00"
    corrected["line_items"][0]["qty"] = "9"
    corrected["po_number"] = "PO-1002"
    tagged, unmatched = classify_corrections(
        diff_extraction(RAW, corrected), ["total_amount", "line_items[0]"]
    )
    types = {c.field_path: t for c, t in tagged}
    assert types == {
        "po_number": EXTRACTION_ERROR,
        "total_amount": DOCUMENT_ERROR,
        "line_items[0].qty": DOCUMENT_ERROR,
        "line_items[0].line_total": DOCUMENT_ERROR,
    }
    assert unmatched == []


def test_classify_defaults_to_extraction_error_and_reports_unknown_paths():
    corrected = _copy()
    corrected["total_amount"] = "1190.00"
    tagged, unmatched = classify_corrections(diff_extraction(RAW, corrected), ["subtotal", "line_items[1]"])
    assert [t for _, t in tagged] == [EXTRACTION_ERROR]
    assert unmatched == ["subtotal", "line_items[1]"]


def test_prefix_match_does_not_bleed_across_line_indexes():
    # "line_items[1]" must not mark "line_items[10].qty"
    raw = {"line_items": [{"qty": "1"}] * 11}
    corrected = {"line_items": [{"qty": "1"}] * 10 + [{"qty": "2"}]}
    tagged, _ = classify_corrections(diff_extraction(raw, corrected), ["line_items[1]"])
    assert [(c.field_path, t) for c, t in tagged] == [("line_items[10].qty", EXTRACTION_ERROR)]
