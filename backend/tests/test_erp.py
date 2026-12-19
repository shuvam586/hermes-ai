import json
from decimal import Decimal
from uuid import uuid4

import polars as pl
import pytest

from backend.app import erp
from backend.app.erp import (
    SpecCompileError,
    compile_and_transform,
    compute_header_fingerprint,
    detect_semantic_drift,
    detect_structural_drift,
    profile_erp_file,
    representative_samples,
    suggest_renames,
)
from backend.app.models import ColumnMapping, MappingSpecPayload, TransformOp


# ---------------------------------------------------------------- profiling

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


def test_samples_show_every_value_shape():
    values = ["10-Jan-27", "11-Jan-27", "12-Jan-27", "14-Jan-27", "15-Jan-27", "16-Jan-27", "17/01/2027", "18-Jan-27"]
    assert representative_samples(values) == values[:5] + ["17/01/2027"]


# ---------------------------------------------------------------- compiling

def _price_spec(price_ops=None, date_fmt="%Y-%m-%d") -> MappingSpecPayload:
    price_ops = price_ops or ["to_decimal"]
    return MappingSpecPayload(
        column_mappings=[
            ColumnMapping(target_field="po_number", source_col="PO", confidence=1.0),
            ColumnMapping(target_field="vendor_name", source_col="VENDOR", confidence=1.0),
            ColumnMapping(target_field="sku", source_col="SKU", confidence=1.0),
            ColumnMapping(
                target_field="ordered_qty", source_col="QTY",
                transforms=[TransformOp(op="to_decimal")], confidence=1.0,
            ),
            ColumnMapping(
                target_field="unit_price", source_col="PRICE",
                transforms=[TransformOp(op=o) for o in price_ops], confidence=1.0,
            ),
            ColumnMapping(
                target_field="expected_delivery_date", source_col="DATE",
                transforms=[TransformOp(op="parse_date", format=date_fmt)], confidence=1.0,
            ),
        ]
    )


def _price_df(rows: list[tuple]) -> pl.DataFrame:
    return pl.DataFrame(
        rows, schema=["PO", "VENDOR", "SKU", "QTY", "PRICE", "DATE"], orient="row"
    )


def test_profiler_and_compiler_on_dirty_legacy_csv():
    dirty_csv = (
        "ACME ERP EXPORT - GENERATED 2026-12-12\n"
        "CONFIDENTIAL INTERNAL REPORT\n"
        "PO_NO,VENDOR,ITEM_SKU,QTY_GRAMS,NET_RATE,DELIV_DT\n"
        "PO-1001,Bharat Steel Works,SKU-99,250000,\"₹ 1,45,000.00\",14-Nov-26\n"
        "PO-1002,Apex Polymers,SKU-42,50000,\"Rs. 9,200\",18-Nov-26\n"
    ).encode("utf-8")

    df, profile = profile_erp_file(dirty_csv, "acme_export.csv")
    assert profile.header_row_index == 2
    assert profile.row_count == 2

    spec = MappingSpecPayload(
        column_mappings=[
            ColumnMapping(target_field="po_number", source_col="PO_NO", transforms=[TransformOp(op="trim")], confidence=1.0),
            ColumnMapping(target_field="vendor_name", source_col="VENDOR", transforms=[TransformOp(op="trim")], confidence=1.0),
            ColumnMapping(target_field="sku", source_col="ITEM_SKU", transforms=[TransformOp(op="uppercase")], confidence=1.0),
            ColumnMapping(
                target_field="ordered_qty",
                source_col="QTY_GRAMS",
                transforms=[TransformOp(op="to_decimal"), TransformOp(op="multiply", factor=0.001)],
                confidence=0.95,
            ),
            ColumnMapping(
                target_field="unit_price",
                source_col="NET_RATE",
                transforms=[TransformOp(op="strip_currency"), TransformOp(op="remove_commas"), TransformOp(op="to_decimal")],
                confidence=0.98,
            ),
            ColumnMapping(
                target_field="expected_delivery_date",
                source_col="DELIV_DT",
                transforms=[TransformOp(op="parse_date", format="%d-%b-%y")],
                confidence=0.95,
            ),
            ColumnMapping(target_field="unit_of_measure", constant_value="KG", confidence=1.0),
        ]
    )

    res = compile_and_transform(df, spec)
    assert res.rows_valid == 2
    assert res.valid_rows[0]["ordered_qty"] == Decimal("250.000")
    assert res.valid_rows[0]["unit_price"] == Decimal("145000.00")
    assert res.valid_rows[1]["unit_price"] == Decimal("9200.00")
    assert res.coercion_warnings == []


def test_numeric_fields_are_exact_decimals_not_floats():
    res = compile_and_transform(_price_df([("PO-1", "V", "S", "0.1", "0.1", "2026-01-01")]), _price_spec())
    row = res.valid_rows[0]
    assert type(row["ordered_qty"]) is Decimal
    assert type(row["unit_price"]) is Decimal
    assert row["unit_price"] == Decimal("0.10")


def test_rounding_is_half_up_not_bankers():
    # Polars alone would round 1.005 -> 1.00 (half-even). The spec requires ROUND_HALF_UP.
    res = compile_and_transform(
        _price_df([
            ("PO-1", "V", "S1", "2.0005", "1.005", "2026-01-01"),
            ("PO-1", "V", "S2", "1", "2.675", "2026-01-01"),
        ]),
        _price_spec(),
    )
    assert res.valid_rows[0]["unit_price"] == Decimal("1.01")
    assert res.valid_rows[0]["ordered_qty"] == Decimal("2.001")
    assert res.valid_rows[1]["unit_price"] == Decimal("2.68")


def test_multiply_factor_is_exact():
    spec = _price_spec()
    spec.column_mappings[3].transforms = [
        TransformOp(op="to_decimal"), TransformOp(op="multiply", factor=0.001)
    ]
    res = compile_and_transform(_price_df([("PO-1", "V", "S", "1234567", "1", "2026-01-01")]), spec)
    assert res.valid_rows[0]["ordered_qty"] == Decimal("1234.567")


def test_values_too_large_for_numeric_columns_are_invalid():
    res = compile_and_transform(
        _price_df([
            ("PO-1", "V", "S1", "1", "99999999999", "2026-01-01"),   # > NUMERIC(12,2)
            ("PO-1", "V", "S2", "1000000000", "1", "2026-01-01"),    # > NUMERIC(12,3)
            ("PO-1", "V", "S3", "1", "1", "2026-01-01"),
        ]),
        _price_spec(),
    )
    assert [r["sku"] for r in res.valid_rows] == ["S3"]
    assert len(res.invalid_rows) == 2


def test_coercion_warnings_report_failed_values_but_not_blank_cells():
    res = compile_and_transform(
        _price_df([
            ("PO-1", "V", "S1", "1", "10", "2026-01-01"),
            ("PO-1", "V", "S2", "1", "10", "01/02/2026"),   # wrong format: coercion failure
            ("PO-1", "V", "S3", "1", "10", ""),             # blank: already null, not a failure
            ("PO-1", "V", "S4", "1", "abc", "2026-01-04"),  # bad price
        ]),
        _price_spec(),
    )
    warnings = {w["target_field"]: w for w in res.coercion_warnings}
    assert set(warnings) == {"expected_delivery_date", "unit_price"}
    assert warnings["expected_delivery_date"]["failed_count"] == 1
    assert warnings["expected_delivery_date"]["sample_failed_values"] == ["01/02/2026"]
    assert warnings["expected_delivery_date"]["source_col"] == "DATE"
    assert warnings["unit_price"]["sample_failed_values"] == ["abc"]
    # Blank date counts toward the overall null rate but not toward coercion failures
    assert res.field_null_rates["expected_delivery_date"] == 0.5


# ---------------------------------------------------------------- compiling: typed transform chains

# Draft specs with steps in an order the data doesn't fit must compile, not crash.
# Each chain here raised a Polars SchemaError before the transform chain was typed;
# an LLM draft once did the first one on a real upload, which then failed with a 500.

TYPED_DF = pl.DataFrame(
    [("PO-1", "Acme", "SKU-1", "1,200", "₹ 45.50", "28/11/2026"),
     ("PO-2", "Acme", "SKU-2", "3", "", "")],
    schema=["PO", "VENDOR", "SKU", "QTY", "PRICE", "DATE"], orient="row",
)


def _typed_spec(target: str, source: str | None, ops: list[str], constant: str | None = None, fmt: str | None = None):
    base = {
        "po_number": ColumnMapping(target_field="po_number", source_col="PO", confidence=1.0),
        "vendor_name": ColumnMapping(target_field="vendor_name", source_col="VENDOR", confidence=1.0),
        "sku": ColumnMapping(target_field="sku", source_col="SKU", confidence=1.0),
        "ordered_qty": ColumnMapping(target_field="ordered_qty", source_col="QTY",
                                     transforms=[TransformOp(op="remove_commas"), TransformOp(op="to_decimal")],
                                     confidence=1.0),
        "unit_price": ColumnMapping(target_field="unit_price", source_col="PRICE",
                                    transforms=[TransformOp(op="strip_currency"), TransformOp(op="to_decimal")],
                                    constant_value="99", confidence=1.0),  # row 2's price is blank
    }
    base[target] = ColumnMapping(
        target_field=target, source_col=source, constant_value=constant, confidence=0.5,
        transforms=[TransformOp(op=o, format=fmt if o == "parse_date" else None) for o in ops],
    )
    return MappingSpecPayload(column_mappings=list(base.values()))


@pytest.mark.parametrize(
    "target, source, ops, constant",
    [
        ("ordered_qty", "QTY", ["to_decimal", "remove_commas", "to_decimal"], None),  # string op on a decimal
        ("unit_price", "PRICE", ["to_decimal", "trim"], None),                         # numeric target ends as text
        ("ordered_qty", "QTY", ["remove_commas", "to_decimal"], "N/A"),               # text default on a number
        ("expected_delivery_date", "DATE", ["parse_date", "uppercase"], None),        # string op on a date
        ("expected_delivery_date", "QTY", ["to_decimal"], None),                      # a number into a date field
        ("ordered_qty", "DATE", ["parse_date", "multiply"], None),                    # a date into a number field
        ("expected_delivery_date", "DATE", ["parse_date", "parse_date"], "2026-12-01"),
    ],
)
def test_mismatched_step_orders_compile(target, source, ops, constant):
    result = compile_and_transform(TYPED_DF, _typed_spec(target, source, ops, constant, fmt="%d/%m/%Y"))
    assert result.rows_total == 2


def test_a_step_that_does_not_fit_shows_up_as_a_coercion_warning():
    # Date text through to_decimal: no crash, every value fails and is reported
    result = compile_and_transform(TYPED_DF, _typed_spec("expected_delivery_date", "QTY", ["to_decimal"]))
    warning = next(w for w in result.coercion_warnings if w["target_field"] == "expected_delivery_date")
    assert warning["failed_count"] == 2 and warning["sample_failed_values"] == ["1,200", "3"]


def test_string_step_after_to_decimal_still_reads_the_number():
    result = compile_and_transform(TYPED_DF, _typed_spec("ordered_qty", "QTY", ["remove_commas", "to_decimal", "trim", "to_decimal"]))
    assert [r["ordered_qty"] for r in result.valid_rows] == [Decimal("1200.000"), Decimal("3.000")]


def test_numeric_default_fills_only_the_empty_cells():
    result = compile_and_transform(TYPED_DF, _typed_spec("unit_price", "PRICE", ["strip_currency", "to_decimal"], "10"))
    assert [r["unit_price"] for r in result.valid_rows] == [Decimal("45.50"), Decimal("10.00")]


def test_date_default_fills_only_the_empty_cells():
    result = compile_and_transform(TYPED_DF, _typed_spec("expected_delivery_date", "DATE", ["parse_date"], "2026-12-01", fmt="%d/%m/%Y"))
    assert [str(r["expected_delivery_date"]) for r in result.valid_rows] == ["2026-11-28", "2026-12-01"]


def test_anything_polars_still_rejects_becomes_a_readable_error(monkeypatch):
    # Simulate a Polars failure on one field: the error names that field and its source
    real = erp._build_column_expr

    def broken(mapping, cols):
        if mapping.target_field == "sku":
            return pl.col("SKU").cast(pl.Int64).alias("sku")  # strict cast of "SKU-1" fails
        return real(mapping, cols)

    monkeypatch.setattr(erp, "_build_column_expr", broken)
    with pytest.raises(SpecCompileError) as info:
        compile_and_transform(TYPED_DF, _typed_spec("ordered_qty", "QTY", ["to_decimal"]))
    assert info.value.target_field == "sku"
    assert str(info.value).startswith("'sku' (from 'SKU') can't be computed:")


def test_header_case_and_spacing_changes_still_find_the_columns():
    renamed = TYPED_DF.rename({"PO": " po ", "QTY": "qty", "SKU": "Sku"})
    result = compile_and_transform(renamed, _typed_spec("ordered_qty", "QTY", ["remove_commas", "to_decimal"]))
    assert result.rows_valid == 2 and result.valid_rows[0]["po_number"] == "PO-1"


def test_a_spec_keeps_one_mapping_per_field():
    spec = _typed_spec("ordered_qty", "QTY", ["to_decimal"])
    doubled = MappingSpecPayload(column_mappings=spec.column_mappings + [
        ColumnMapping(target_field="sku", source_col="VENDOR", confidence=0.1)])
    assert [m.target_field for m in doubled.column_mappings].count("sku") == 1
    assert next(m for m in doubled.column_mappings if m.target_field == "sku").source_col == "SKU"


def test_parse_date_accepts_alternative_formats():
    df = TYPED_DF.with_columns(pl.Series("DATE", ["10-Jan-27", "13/01/2027"]))
    result = compile_and_transform(df, _typed_spec("expected_delivery_date", "DATE", ["parse_date"], fmt="%d-%b-%y|%d/%m/%Y"))
    assert [str(r["expected_delivery_date"]) for r in result.valid_rows] == ["2027-01-10", "2027-01-13"]
    assert result.coercion_warnings == []


# ---------------------------------------------------------------- drift

V1_COLUMNS = ["PO_NO", "VENDOR", "ITEM_SKU", "QTY_GRAMS", "NET_RATE", "DELIV_DT"]


def _drift_spec() -> MappingSpecPayload:
    return MappingSpecPayload(
        column_mappings=[
            ColumnMapping(target_field="po_number", source_col="PO_NO", confidence=1.0),
            ColumnMapping(target_field="vendor_name", source_col="VENDOR", confidence=1.0),
            ColumnMapping(target_field="sku", source_col="ITEM_SKU", confidence=1.0),
            ColumnMapping(
                target_field="ordered_qty", source_col="QTY_GRAMS",
                transforms=[TransformOp(op="to_decimal")], confidence=1.0,
            ),
            ColumnMapping(
                target_field="unit_price", source_col="NET_RATE",
                transforms=[TransformOp(op="to_decimal")], confidence=1.0,
            ),
            ColumnMapping(
                target_field="expected_delivery_date", source_col="DELIV_DT",
                transforms=[TransformOp(op="parse_date", format="%Y-%m-%d")], confidence=1.0,
            ),
        ]
    )


def _drift_csv(dates: list[str]) -> bytes:
    lines = [",".join(V1_COLUMNS)]
    lines += [f"PO-{i},Vendor,SKU-{i},1000,10.50,{d}" for i, d in enumerate(dates)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _semantic(dates: list[str]):
    df, profile = profile_erp_file(_drift_csv(dates), "batch.csv")
    spec = _drift_spec()
    return detect_semantic_drift(uuid4(), 1, spec, compile_and_transform(df, spec), profile)


def test_structural_drift_on_renamed_column():
    drift = detect_structural_drift(
        incoming_columns=["PO_NO", "VENDOR", "ITEM_SKU", "QTY_GRAMS", "UNIT_COST_INR", "DELIV_DT"],
        existing_specs=[{"id": uuid4(), "version": 1, "source_columns": V1_COLUMNS}],
    )
    assert drift is not None
    assert drift.drift_type == "STRUCTURAL"
    assert drift.missing_columns == ["NET_RATE"]
    assert drift.new_columns == ["UNIT_COST_INR"]
    # Names share too little for a confident hint; the LLM patch has to decide
    assert drift.rename_candidates == {}


def test_structural_drift_gives_rename_hint_for_similar_names():
    drift = detect_structural_drift(
        incoming_columns=["PO_NO", "VENDOR", "ITEM_SKU", "QTY_GRAMS", "NET_RATE", "DELIVERY_DT"],
        existing_specs=[{"id": uuid4(), "version": 1, "source_columns": V1_COLUMNS}],
    )
    assert drift is not None
    assert drift.rename_candidates == {"DELIV_DT": "DELIVERY_DT"}


def test_unrelated_headers_are_cold_start_not_drift():
    drift = detect_structural_drift(
        incoming_columns=["EBELN", "MATNR", "MENGE", "NETPR"],
        existing_specs=[{"id": uuid4(), "version": 1, "source_columns": V1_COLUMNS}],
    )
    assert drift is None


def test_rename_hints_are_one_to_one():
    hints = suggest_renames(["QTY", "QTY_1"], ["QTY_2"])
    assert len(hints) == 1
    assert list(hints.values()) == ["QTY_2"]


def test_semantic_drift_on_date_format_shift_reports_failing_column_samples():
    dates = ["2026-11-14"] * 8 + ["14/11/2026", "15/11/2026"]   # 20% shifted format
    drift = _semantic(dates)
    assert drift is not None
    assert drift.drift_type == "SEMANTIC"
    assert set(drift.failing_fields) == {"expected_delivery_date"}
    info = drift.failing_fields["expected_delivery_date"]
    assert info["source_col"] == "DELIV_DT"
    assert info["newly_null_pct"] == 0.2
    # Samples come from the failing column and are the values that failed,
    # not the first column's samples ("PO-0", ...)
    assert info["sample_raw_values"] == ["14/11/2026", "15/11/2026"]


def test_blank_cells_alone_are_not_semantic_drift():
    dates = ["2026-11-14"] * 8 + ["", ""]   # 20% blank, but nothing failed to parse
    assert _semantic(dates) is None


def test_failures_at_or_below_threshold_are_not_drift():
    dates = ["2026-11-14"] * 19 + ["14/11/2026"]   # exactly 5%
    assert _semantic(dates) is None


def test_semantic_drift_ignores_unmonitored_fields():
    df = pl.DataFrame(
        {"PO_NO": ["PO-1", "PO-2"], "VENDOR": ["V", "V"], "ITEM_SKU": ["A", "B"],
         "QTY_GRAMS": ["1", "1"], "NET_RATE": ["1", "1"], "DELIV_DT": ["2026-01-01"] * 2,
         "DESC": ["x", "y"]}
    )
    spec = _drift_spec()
    spec.column_mappings.append(
        ColumnMapping(target_field="description", source_col="DESC",
                      transforms=[TransformOp(op="to_decimal")], confidence=1.0)
    )
    _, profile = profile_erp_file(df.write_csv().encode(), "b.csv")
    assert detect_semantic_drift(uuid4(), 1, spec, compile_and_transform(df, spec), profile) is None
