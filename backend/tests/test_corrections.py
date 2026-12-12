from backend.app.corrections import (
    DOCUMENT_ERROR,
    EXTRACTION_ERROR,
    as_dict,
    classify_corrections,
    diff_extraction,
)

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
