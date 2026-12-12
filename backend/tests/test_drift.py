from uuid import uuid4

import polars as pl

from backend.app.compiler import compile_and_transform
from backend.app.drift_detector import (
    detect_semantic_drift,
    detect_structural_drift,
    suggest_renames,
)
from backend.app.profiler import profile_erp_file
from backend.app.schemas import ColumnMapping, MappingSpecPayload, TransformOp

V1_COLUMNS = ["PO_NO", "VENDOR", "ITEM_SKU", "QTY_GRAMS", "NET_RATE", "DELIV_DT"]


def _spec() -> MappingSpecPayload:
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


def _csv(dates: list[str]) -> bytes:
    lines = [",".join(V1_COLUMNS)]
    lines += [f"PO-{i},Vendor,SKU-{i},1000,10.50,{d}" for i, d in enumerate(dates)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _semantic(dates: list[str]):
    df, profile = profile_erp_file(_csv(dates), "batch.csv")
    spec = _spec()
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
    spec = _spec()
    spec.column_mappings.append(
        ColumnMapping(target_field="description", source_col="DESC",
                      transforms=[TransformOp(op="to_decimal")], confidence=1.0)
    )
    _, profile = profile_erp_file(df.write_csv().encode(), "b.csv")
    assert detect_semantic_drift(uuid4(), 1, spec, compile_and_transform(df, spec), profile) is None
