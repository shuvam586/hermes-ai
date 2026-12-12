from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
import polars as pl
from backend.app.schemas import ColumnMapping, MappingSpecPayload, TransformOp

REQUIRED_PO_FIELDS = {
    "po_number",
    "vendor_name",
    "sku",
    "ordered_qty",
    "unit_price",
}

ALL_CANONICAL_FIELDS = [
    "po_number",
    "vendor_name",
    "sku",
    "description",
    "ordered_qty",
    "unit_of_measure",
    "unit_price",
    "currency",
    "expected_delivery_date",
]

# Working precision inside Polars. Final rounding to the DB scale happens in Python
# with ROUND_HALF_UP, because Polars rounds half-to-even when narrowing a Decimal.
WORKING_DECIMAL = pl.Decimal(38, 9)
QTY_QUANTUM = Decimal("0.001")    # NUMERIC(12, 3)
PRICE_QUANTUM = Decimal("0.01")   # NUMERIC(12, 2)
QTY_MAX = Decimal("1e9")          # NUMERIC(12, 3) holds |x| < 10^9
PRICE_MAX = Decimal("1e10")       # NUMERIC(12, 2) holds |x| < 10^10


@dataclass
class CompilationResult:
    valid_rows: list[dict[str, Any]]
    invalid_rows: list[dict[str, Any]]
    rows_total: int
    rows_valid: int
    field_null_rates: dict[str, float]
    # Per target field: non-empty raw cells that coercion turned into null.
    # {target: {"source_col", "failed_count", "failed_pct", "sample_failed_values"}}
    coercion_failures: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def coercion_warnings(self) -> list[dict[str, Any]]:
        return [
            {
                "target_field": target,
                **info,
                "message": (
                    f"{info['failed_count']} of {self.rows_total} non-empty values in "
                    f"'{info['source_col']}' could not be coerced for '{target}'."
                ),
            }
            for target, info in sorted(self.coercion_failures.items())
        ]


def _apply_transform(expr: pl.Expr, step: TransformOp) -> pl.Expr:
    op = step.op
    if op == "trim":
        return expr.str.strip_chars()
    if op == "uppercase":
        return expr.str.to_uppercase()
    if op == "strip_currency":
        # Removes common currency symbols, codes, and surrounding spaces
        return expr.str.replace_all(r"(?i)(₹|\$|€|£|rs\.?|inr|usd|eur|gbp|\s+)", "")
    if op == "remove_commas":
        return expr.str.replace_all(",", "")
    if op == "to_decimal":
        return expr.cast(WORKING_DECIMAL, strict=False)
    if op == "multiply":
        factor = Decimal(str(step.factor)) if step.factor is not None else Decimal("1")
        return expr.cast(WORKING_DECIMAL, strict=False) * pl.lit(factor)
    if op == "parse_date":
        fmt = step.format or "%Y-%m-%d"
        return expr.str.strip_chars().str.to_date(format=fmt, strict=False)
    return expr


def _build_column_expr(mapping: ColumnMapping, available_cols: set[str]) -> pl.Expr:
    target = mapping.target_field

    if mapping.source_col and mapping.source_col in available_cols:
        # Treat empty strings as null prior to transformation
        base = pl.col(mapping.source_col).cast(pl.Utf8, strict=False).str.strip_chars()
        expr = pl.when(base == "").then(None).otherwise(base)

        for step in mapping.transforms:
            expr = _apply_transform(expr, step)

        # Apply default constant fallback if cell remained null after transforms
        if mapping.constant_value is not None:
            expr = expr.fill_null(pl.lit(mapping.constant_value))
    elif mapping.constant_value is not None:
        expr = pl.lit(mapping.constant_value)
    else:
        expr = pl.lit(None)

    # Final canonical type alignment
    if target in {"ordered_qty", "unit_price"}:
        expr = expr.cast(WORKING_DECIMAL, strict=False)
    elif target == "expected_delivery_date":
        expr = expr.cast(pl.Date, strict=False)
    else:
        expr = expr.cast(pl.Utf8, strict=False)

    return expr.alias(target)


def compile_and_transform(
    df: pl.DataFrame,
    spec: MappingSpecPayload,
    limit: int | None = None,
) -> CompilationResult:
    working_df = df.head(limit) if limit is not None else df
    rows_total = working_df.height
    if rows_total == 0:
        return CompilationResult([], [], 0, 0, {}, {})

    available_cols = set(working_df.columns)
    mapped_targets = {m.target_field for m in spec.column_mappings}

    exprs: list[pl.Expr] = [
        _build_column_expr(m, available_cols) for m in spec.column_mappings
    ]

    # Ensure unmapped optional canonical columns exist with sensible defaults
    defaults: dict[str, Any] = {
        "unit_of_measure": "EA",
        "currency": "INR",
    }
    for canonical in ALL_CANONICAL_FIELDS:
        if canonical not in mapped_targets:
            exprs.append(pl.lit(defaults.get(canonical)).alias(canonical))

    transformed = working_df.select(exprs)

    # Compute null rate per mapped field (used for Semantic Drift detection)
    field_null_rates: dict[str, float] = {}
    for target in mapped_targets:
        null_cnt = transformed.get_column(target).null_count()
        field_null_rates[target] = round(null_cnt / rows_total, 4)

    # Coercion failures: raw cell had a value, transformed cell is null
    coercion_failures: dict[str, dict[str, Any]] = {}
    for m in spec.column_mappings:
        if not m.source_col or m.source_col not in available_cols:
            continue
        raw = working_df.get_column(m.source_col).cast(pl.Utf8, strict=False).str.strip_chars()
        raw_present = raw.is_not_null() & (raw != "")
        failed = raw.filter(raw_present & transformed.get_column(m.target_field).is_null())
        if failed.len() > 0:
            coercion_failures[m.target_field] = {
                "source_col": m.source_col,
                "failed_count": failed.len(),
                "failed_pct": round(failed.len() / rows_total, 4),
                "sample_failed_values": failed.unique(maintain_order=True).head(5).to_list(),
            }

    # A row is valid iff all required canonical PO fields are non-null, qty > 0,
    # price >= 0, and both fit their NUMERIC column after rounding.
    valid_cond = pl.lit(True)
    for req in REQUIRED_PO_FIELDS:
        valid_cond = valid_cond & pl.col(req).is_not_null()
    valid_cond = (
        valid_cond
        & (pl.col("ordered_qty") > 0)
        & (pl.col("ordered_qty") < pl.lit(QTY_MAX - QTY_QUANTUM / 2))
        & (pl.col("unit_price") >= 0)
        & (pl.col("unit_price") < pl.lit(PRICE_MAX - PRICE_QUANTUM / 2))
    )

    valid_df = transformed.filter(valid_cond)
    invalid_df = transformed.filter(~valid_cond)

    # Round to the DB scale with ROUND_HALF_UP (exact Decimal, never float)
    valid_rows = valid_df.to_dicts()
    for row in valid_rows:
        row["ordered_qty"] = row["ordered_qty"].quantize(QTY_QUANTUM, rounding=ROUND_HALF_UP)
        row["unit_price"] = row["unit_price"].quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)

    return CompilationResult(
        valid_rows=valid_rows,
        invalid_rows=invalid_df.to_dicts(),
        rows_total=rows_total,
        rows_valid=len(valid_rows),
        field_null_rates=field_null_rates,
        coercion_failures=coercion_failures,
    )