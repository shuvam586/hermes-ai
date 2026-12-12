from decimal import Decimal

import polars as pl

from backend.app.compiler import compile_and_transform
from backend.app.profiler import profile_erp_file
from backend.app.schemas import ColumnMapping, MappingSpecPayload, TransformOp


def _spec(price_ops=None, date_fmt="%Y-%m-%d") -> MappingSpecPayload:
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


def _df(rows: list[tuple]) -> pl.DataFrame:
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
    res = compile_and_transform(_df([("PO-1", "V", "S", "0.1", "0.1", "2026-01-01")]), _spec())
    row = res.valid_rows[0]
    assert type(row["ordered_qty"]) is Decimal
    assert type(row["unit_price"]) is Decimal
    assert row["unit_price"] == Decimal("0.10")


def test_rounding_is_half_up_not_bankers():
    # Polars alone would round 1.005 -> 1.00 (half-even). The spec requires ROUND_HALF_UP.
    res = compile_and_transform(
        _df([
            ("PO-1", "V", "S1", "2.0005", "1.005", "2026-01-01"),
            ("PO-1", "V", "S2", "1", "2.675", "2026-01-01"),
        ]),
        _spec(),
    )
    assert res.valid_rows[0]["unit_price"] == Decimal("1.01")
    assert res.valid_rows[0]["ordered_qty"] == Decimal("2.001")
    assert res.valid_rows[1]["unit_price"] == Decimal("2.68")


def test_multiply_factor_is_exact():
    spec = _spec()
    spec.column_mappings[3].transforms = [
        TransformOp(op="to_decimal"), TransformOp(op="multiply", factor=0.001)
    ]
    res = compile_and_transform(_df([("PO-1", "V", "S", "1234567", "1", "2026-01-01")]), spec)
    assert res.valid_rows[0]["ordered_qty"] == Decimal("1234.567")


def test_values_too_large_for_numeric_columns_are_invalid():
    res = compile_and_transform(
        _df([
            ("PO-1", "V", "S1", "1", "99999999999", "2026-01-01"),   # > NUMERIC(12,2)
            ("PO-1", "V", "S2", "1000000000", "1", "2026-01-01"),    # > NUMERIC(12,3)
            ("PO-1", "V", "S3", "1", "1", "2026-01-01"),
        ]),
        _spec(),
    )
    assert [r["sku"] for r in res.valid_rows] == ["S3"]
    assert len(res.invalid_rows) == 2


def test_coercion_warnings_report_failed_values_but_not_blank_cells():
    res = compile_and_transform(
        _df([
            ("PO-1", "V", "S1", "1", "10", "2026-01-01"),
            ("PO-1", "V", "S2", "1", "10", "01/02/2026"),   # wrong format: coercion failure
            ("PO-1", "V", "S3", "1", "10", ""),             # blank: already null, not a failure
            ("PO-1", "V", "S4", "1", "abc", "2026-01-04"),  # bad price
        ]),
        _spec(),
    )
    warnings = {w["target_field"]: w for w in res.coercion_warnings}
    assert set(warnings) == {"expected_delivery_date", "unit_price"}
    assert warnings["expected_delivery_date"]["failed_count"] == 1
    assert warnings["expected_delivery_date"]["sample_failed_values"] == ["01/02/2026"]
    assert warnings["expected_delivery_date"]["source_col"] == "DATE"
    assert warnings["unit_price"]["sample_failed_values"] == ["abc"]
    # Blank date counts toward the overall null rate but not toward coercion failures
    assert res.field_null_rates["expected_delivery_date"] == 0.5
