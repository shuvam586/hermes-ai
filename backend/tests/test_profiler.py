import json

from backend.app.profiler import compute_header_fingerprint, profile_erp_file


def test_nested_json_lines_explode_to_one_row_per_line():
    payload = {
        "export_meta": {"system": "NetSuite"},
        "purchase_orders": [
            {
                "po_number": "PO-3001",
                "vendor": {"name": "Nilgiri", "gstin": "33AAA"},
                "tags": ["urgent"],
                "lines": [
                    {"sku": "A", "qty": 1, "unit_price": 2.5},
                    {"sku": "B", "qty": 3, "unit_price": 4},
                ],
            },
            {"po_number": "PO-3002", "vendor": {"name": "Coro"}, "lines": [{"sku": "C", "qty": 5, "unit_price": 6}]},
        ],
    }
    df, profile = profile_erp_file(json.dumps(payload).encode(), "orders.json")
    assert df.height == 3
    assert df.get_column("po_number").to_list() == ["PO-3001", "PO-3001", "PO-3002"]
    assert df.get_column("lines.sku").to_list() == ["A", "B", "C"]
    assert df.get_column("vendor.name").to_list() == ["Nilgiri", "Nilgiri", "Coro"]
    # Leftover lists are kept as JSON text so every column is a scalar
    assert df.get_column("tags").to_list()[0] == '["urgent"]'
    dtypes = {c.column_name: c.inferred_dtype for c in profile.columns}
    assert dtypes["lines.qty"] == "numeric_like"


def test_flat_json_records_still_load():
    df, _ = profile_erp_file(json.dumps([{"po": "1", "sku": "A"}]).encode(), "flat.json")
    assert df.columns == ["po", "sku"] and df.height == 1


def test_latin1_csv_with_title_rows():
    raw = (
        "REPORT TITLE\n"
        "EXPORTED BY X\n"
        "PO_NO,VENDOR,QTY\n"
        "PO-1,Société Godavari,5\n"
    ).encode("latin1")
    df, profile = profile_erp_file(raw, "legacy.csv")
    assert profile.header_row_index == 2
    assert df.get_column("VENDOR").to_list() == ["Société Godavari"]


def test_fingerprint_ignores_order_case_and_whitespace():
    assert compute_header_fingerprint(["PO_NO", " Vendor "]) == compute_header_fingerprint(["vendor", "po_no"])
