import json
from datetime import date
from decimal import Decimal
from uuid import UUID

from backend.app.erp import SpecCompileError
from backend.app.worker import (
    DROPPED_SAMPLE,
    UnreadableFile,
    dropped_sample,
    error_text,
    merge_repeated_lines,
    po_lock_key,
)

CLIENT = UUID("ea116ea3-00f0-488f-9a27-a2277064954b")


def test_po_lock_key_matches_how_po_numbers_are_compared():
    # Same normalisation as the PO lookup (UPPER(TRIM(...))), so two invoices that
    # reference one PO with different spacing or case take the same lock
    assert po_lock_key(CLIENT, " po-1005 ") == po_lock_key(CLIENT, "PO-1005")


def test_po_lock_key_differs_by_client_and_po_and_fits_bigint():
    other = UUID("00000000-0000-0000-0000-000000000001")
    keys = {po_lock_key(CLIENT, "PO-1005"), po_lock_key(CLIENT, "PO-1006"), po_lock_key(other, "PO-1005")}
    assert len(keys) == 3
    assert all(-(2**63) <= k < 2**63 for k in keys)


def test_error_text_names_the_exception_and_is_capped():
    assert error_text(ValueError("bad file")) == "ValueError: bad file"
    assert len(error_text(RuntimeError("x" * 5000))) == 2000


def test_dropped_sample_is_json_safe_and_capped():
    assert dropped_sample([]) is None
    rows = [{"po_number": "PO-1", "sku": None, "ordered_qty": Decimal("5.5"), "expected_delivery_date": date(2026, 1, 2)}] * 30
    sample = dropped_sample(rows)
    assert len(sample) == DROPPED_SAMPLE
    assert sample[0] == {"po_number": "PO-1", "sku": None, "ordered_qty": "5.5", "expected_delivery_date": "2026-01-02"}
    json.dumps(sample)  # storable as JSONB


def test_repeated_po_lines_are_merged_before_upsert():
    rows = [
        {"po_number": "PO-1", "sku": "SKU-1", "ordered_qty": Decimal("10"), "expected_delivery_date": date(2026, 12, 9)},
        {"po_number": "PO-1", "sku": "SKU-2", "ordered_qty": Decimal("1"), "expected_delivery_date": None},
        {"po_number": "PO-1", "sku": "SKU-1", "ordered_qty": Decimal("5"), "expected_delivery_date": date(2026, 12, 2)},
    ]
    merged = merge_repeated_lines(rows)
    assert [(r["sku"], r["ordered_qty"], r["expected_delivery_date"]) for r in merged] == [
        ("SKU-1", Decimal("15"), date(2026, 12, 2)), ("SKU-2", Decimal("1"), None)]


def test_error_text_passes_operator_messages_through():
    assert error_text(SpecCompileError("'sku' can't be computed")) == "The mapping can't run: 'sku' can't be computed"
    assert error_text(UnreadableFile("Couldn't read the file: no rows")) == "Couldn't read the file: no rows"
