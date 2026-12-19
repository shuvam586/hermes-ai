"""
The ERP ingestion pipeline, all deterministic (no LLM, no I/O):

  1. Profiling: load CSV / XLSX / JSON, find the real header row, fingerprint the
     headers (SHA-256) and profile each column for the LLM that drafts a mapping.
  2. Compiling: run a MappingSpec's transform DSL as vectorized Polars expressions
     (strict=False casts, exact Decimals rounded ROUND_HALF_UP).
  3. Drift: structural (Jaccard similarity of headers) and semantic (a spec that
     now fails to convert > 5% of a monitored field's values).
"""
import csv
import difflib
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import polars as pl

from backend.app.models import (
    ColumnMapping,
    ColumnProfile,
    DriftReport,
    FileProfile,
    MappingSpecPayload,
    TransformOp,
)


# ==============================================================================
# 1. Profiling
# ==============================================================================

DATE_REGEX = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}-[A-Za-z]{3}-\d{2,4})$"
)
NUMERIC_REGEX = re.compile(r"^[₹$€£]?\s*-?[\d,]+(\.\d+)?\s*(INR|USD|EUR|GBP)?$", re.IGNORECASE)


def _explode_nested_lines(records: list) -> list[dict]:
    """
    Turns header records with a nested list of line dicts (e.g. an order with
    `lines: [...]`) into one flat row per line. Parent fields keep their names;
    line fields are prefixed with the list key (`lines.sku`). Nested dicts are
    left for `json_normalize` to flatten with dotted names.
    """
    out: list[dict] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        list_keys = [
            k for k, v in rec.items()
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)
        ]
        if not list_keys:
            out.append(_lists_to_text(rec))
            continue
        key = list_keys[0]  # explode the first line list; others stay as JSON text
        parent = {k: v for k, v in rec.items() if k != key}
        for line in rec[key]:
            out.append(_lists_to_text(parent | {f"{key}.{k}": v for k, v in line.items()}))
    return out


def _lists_to_text(rec: dict) -> dict:
    """Leftover list values become JSON text so every column profiles as a scalar."""
    return {
        k: json.dumps(v) if isinstance(v, list)
        else _lists_to_text(v) if isinstance(v, dict)
        else v
        for k, v in rec.items()
    }


def _load_raw_dataframe(file_bytes: bytes, filename: str) -> tuple[pl.DataFrame, int]:
    """
    Loads .csv, .xlsx, or .json into a Polars DataFrame.
    For CSV/XLSX, scans the first 10 rows without headers to detect and promote
    the true header row above any metadata title lines.
    Returns (cleaned_dataframe, header_row_index).
    """
    ext = Path(filename).suffix.lower()

    if ext == ".json":
        payload = json.loads(file_bytes.decode("utf-8-sig"))
        records = payload if isinstance(payload, list) else next(
            (v for v in payload.values() if isinstance(v, list)), [payload]
        )
        df = pl.json_normalize(_explode_nested_lines(records))
        return df, 0

    if ext == ".csv":
        try:
            text = file_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = file_bytes.decode("latin1")

        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            raise ValueError("Uploaded CSV file contains no rows.")

        max_cols = max(len(r) for r in rows)
        padded_rows = [r + [None] * (max_cols - len(r)) for r in rows]
        schema = {f"col_{i}": pl.Utf8 for i in range(max_cols)}
        raw_df = pl.DataFrame(padded_rows, schema=schema, orient="row")
    elif ext in {".xlsx", ".xls"}:
        raw_df = pl.read_excel(
            io.BytesIO(file_bytes),
            has_header=False,
        )
        # Cast all columns to Utf8 uniformly before scanning header rows
        raw_df = raw_df.select([pl.col(c).cast(pl.Utf8, strict=False) for c in raw_df.columns])
    else:
        raise ValueError(f"Unsupported ERP file extension: {ext}")

    if raw_df.is_empty():
        raise ValueError("Uploaded ERP file contains no rows.")

    # Smart Header Row Detection over the first 10 rows
    scan_limit = min(10, raw_df.height)
    total_cols = max(raw_df.width, 1)
    best_row_idx = 0
    best_score = -1.0

    for idx in range(scan_limit):
        row_vals = [
            str(v).strip()
            for v in raw_df.row(idx)
            if v is not None and str(v).strip() != ""
        ]
        if not row_vals:
            continue
        # Penalize purely numeric data rows so actual text headers win ties
        text_like = sum(1 for v in row_vals if not NUMERIC_REGEX.match(v))
        score = (len(set(row_vals)) / total_cols) + (0.25 * (text_like / total_cols))
        if score > best_score:
            best_score = score
            best_row_idx = idx

    raw_headers = raw_df.row(best_row_idx)
    seen: dict[str, int] = {}
    clean_headers: list[str] = []
    for i, val in enumerate(raw_headers):
        base = str(val).strip() if (val is not None and str(val).strip()) else f"unnamed_{i}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        clean_headers.append(base if count == 0 else f"{base}_{count}")

    data_df = raw_df.slice(best_row_idx + 1)
    data_df.columns = clean_headers
    # Drop completely empty rows
    data_df = data_df.filter(
        ~pl.all_horizontal(pl.all().is_null() | (pl.all().cast(pl.Utf8).str.strip_chars() == ""))
    )
    return data_df, best_row_idx


def compute_header_fingerprint(columns: list[str]) -> str:
    normalized = sorted(col.strip().lower() for col in columns if col.strip())
    canonical_str = "|".join(normalized)
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


def _shape(value: str) -> str:
    """'10-Jan-27' -> '99-Aaa-99': what a value looks like, ignoring which digits and letters."""
    return re.sub(r"[A-Za-z]", "a", re.sub(r"\d", "9", value))


def representative_samples(distinct: list[str], base: int = 5, extra: int = 3) -> list[str]:
    """
    The first `base` distinct values, plus up to `extra` more whose shape isn't
    shown yet. An export that mixes date formats then shows each format to the
    LLM drafting the mapping, even when the odd one out is rare.
    """
    picked = distinct[:base]
    shapes = {_shape(v) for v in picked}
    for v in distinct[base:]:
        if len(picked) >= base + extra:
            break
        if _shape(v) not in shapes:
            picked.append(v)
            shapes.add(_shape(v))
    return picked


def _infer_column_dtype(samples: list[str]) -> str:
    if not samples:
        return "string"
    num_hits = sum(1 for s in samples if NUMERIC_REGEX.match(s))
    date_hits = sum(1 for s in samples if DATE_REGEX.match(s))
    n = len(samples)
    if num_hits / n >= 0.8:
        return "numeric_like"
    if date_hits / n >= 0.8:
        return "date_like"
    if (num_hits > 0 and date_hits > 0) or (0 < num_hits / n < 0.8) or (0 < date_hits / n < 0.8):
        return "mixed"
    return "string"


def profile_erp_file(file_bytes: bytes, filename: str) -> tuple[pl.DataFrame, FileProfile]:
    df, header_row_idx = _load_raw_dataframe(file_bytes, filename)
    fingerprint = compute_header_fingerprint(df.columns)
    row_count = df.height

    col_profiles: list[ColumnProfile] = []
    for col in df.columns:
        series = df.get_column(col).cast(pl.Utf8, strict=False)
        cleaned = series.str.strip_chars()
        is_empty = cleaned.is_null() | (cleaned == "")
        null_count = int(is_empty.sum())
        null_pct = round(null_count / row_count, 4) if row_count > 0 else 1.0

        non_null = cleaned.filter(~is_empty)
        unique_count = int(non_null.n_unique())
        distinct_samples = non_null.unique(maintain_order=True).head(25).to_list()
        inferred_dtype = _infer_column_dtype(distinct_samples)

        col_profiles.append(
            ColumnProfile(
                column_name=col,
                inferred_dtype=inferred_dtype,
                null_pct=null_pct,
                unique_count=unique_count,
                sample_values=representative_samples(distinct_samples),
            )
        )

    profile = FileProfile(
        header_row_index=header_row_idx,
        header_fingerprint=fingerprint,
        row_count=row_count,
        columns=col_profiles,
    )
    return df, profile


# ==============================================================================
# 2. Compiling a MappingSpec to Polars
# ==============================================================================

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


class SpecCompileError(ValueError):
    """A mapping spec that Polars cannot run, with the field it failed on.

    The transform chain is typed so that this should not happen (see
    `_apply_transform`); it is the backstop that turns anything left into a
    message an operator can act on, instead of a 500.
    """

    def __init__(self, message: str, target_field: str | None = None) -> None:
        super().__init__(message)
        self.target_field = target_field


# The type a column expression holds at a point in its transform chain
Kind = Literal["str", "decimal", "date"]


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


def _as_str(expr: pl.Expr, kind: Kind) -> pl.Expr:
    return expr if kind == "str" else expr.cast(pl.Utf8, strict=False)


def _as_decimal(expr: pl.Expr, kind: Kind) -> pl.Expr:
    if kind == "decimal":
        return expr
    # A date has no numeric reading: via text it becomes null, i.e. a coercion warning
    return _as_str(expr, kind).cast(WORKING_DECIMAL, strict=False)


def _as_date(expr: pl.Expr, kind: Kind) -> pl.Expr:
    if kind == "date":
        return expr
    # Polars can't cast text to Date; without a parse_date step, read ISO dates
    return _as_str(expr, kind).str.strip_chars().str.to_date(format="%Y-%m-%d", strict=False)


def _apply_transform(expr: pl.Expr, step: TransformOp, kind: Kind) -> tuple[pl.Expr, Kind]:
    """
    Applies one DSL step and returns the new expression and the type it now holds.
    Every step first brings its input to the type it works on, so any order of
    steps compiles: a step that doesn't fit the data yields nulls, which surface
    as coercion warnings in the preview, never as a Polars type error.
    """
    op = step.op
    if op == "trim":
        return _as_str(expr, kind).str.strip_chars(), "str"
    if op == "uppercase":
        return _as_str(expr, kind).str.to_uppercase(), "str"
    if op == "strip_currency":
        # Removes common currency symbols, codes, and surrounding spaces
        return _as_str(expr, kind).str.replace_all(r"(?i)(₹|\$|€|£|rs\.?|inr|usd|eur|gbp|\s+)", ""), "str"
    if op == "remove_commas":
        return _as_str(expr, kind).str.replace_all(",", ""), "str"
    if op == "to_decimal":
        return _as_decimal(expr, kind), "decimal"
    if op == "multiply":
        factor = Decimal(str(step.factor)) if step.factor is not None else Decimal("1")
        return _as_decimal(expr, kind) * pl.lit(factor), "decimal"
    if op == "parse_date":
        if kind == "date":
            return expr, "date"  # already a date: parsing again would only lose it
        # Several formats separated by "|" (exports that mix them): the first that parses wins
        formats = [f.strip() for f in (step.format or "%Y-%m-%d").split("|") if f.strip()]
        text_expr = _as_str(expr, kind).str.strip_chars()
        parsed = [text_expr.str.to_date(format=f, strict=False) for f in formats]
        return (parsed[0] if len(parsed) == 1 else pl.coalesce(parsed)), "date"
    return expr, kind


def _build_column_expr(mapping: ColumnMapping, available_cols: set[str]) -> pl.Expr:
    target = mapping.target_field
    kind: Kind = "str"

    if mapping.source_col and mapping.source_col in available_cols:
        # Treat empty strings as null prior to transformation
        base = pl.col(mapping.source_col).cast(pl.Utf8, strict=False).str.strip_chars()
        expr = pl.when(base == "").then(None).otherwise(base)
        for step in mapping.transforms:
            expr, kind = _apply_transform(expr, step, kind)
    elif mapping.constant_value is not None:
        expr = pl.lit(mapping.constant_value)
    else:
        expr = pl.lit(None, dtype=pl.Utf8)

    # Final canonical type alignment, then the constant as a fallback for cells
    # still null, converted to the same type so the two always combine
    constant = pl.lit(mapping.constant_value, dtype=pl.Utf8)
    if target in {"ordered_qty", "unit_price"}:
        expr = _as_decimal(expr, kind)
        constant = constant.cast(WORKING_DECIMAL, strict=False)
    elif target == "expected_delivery_date":
        expr = _as_date(expr, kind)
        constant = _as_date(constant, "str")
    else:
        expr = _as_str(expr, kind)
    if mapping.constant_value is not None:
        expr = expr.fill_null(constant)

    return expr.alias(target)


def _first_line(e: Exception) -> str:
    return str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__


def _diagnose(df: pl.DataFrame, spec: MappingSpecPayload, available_cols: set[str], error: Exception) -> SpecCompileError:
    """Finds the mapping that makes Polars fail by running each on its own."""
    sample = df.head(min(df.height, 5))
    for m in spec.column_mappings:
        try:
            sample.select(_build_column_expr(m, available_cols))
        except pl.exceptions.PolarsError as e:
            src = f" (from '{m.source_col}')" if m.source_col else ""
            return SpecCompileError(f"'{m.target_field}'{src} can't be computed: {_first_line(e)}", m.target_field)
    return SpecCompileError(f"The mapping can't be run: {_first_line(error)}")


def _header_key(name: str) -> str:
    # Same normalisation as the header fingerprint (compute_header_fingerprint)
    return name.strip().lower()


def resolve_source_columns(spec: MappingSpecPayload, columns: list[str]) -> MappingSpecPayload:
    """
    Points each mapping at the file's actual column when the names differ only in
    case or surrounding spaces. The header fingerprint ignores both, so such a file
    reuses the spec; without this its columns wouldn't be found and every row would
    silently drop.
    """
    by_key = {_header_key(c): c for c in columns}
    exact = set(columns)
    mappings = []
    for m in spec.column_mappings:
        if m.source_col and m.source_col not in exact and _header_key(m.source_col) in by_key:
            m = m.model_copy(update={"source_col": by_key[_header_key(m.source_col)]})
        mappings.append(m)
    return spec.model_copy(update={"column_mappings": mappings})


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
    spec = resolve_source_columns(spec, working_df.columns)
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

    try:
        transformed = working_df.select(exprs)
    except pl.exceptions.PolarsError as e:
        raise _diagnose(working_df, spec, available_cols, e) from e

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


# ==============================================================================
# 3. Drift detection
# ==============================================================================

STRUCTURAL_SIMILARITY_THRESHOLD = 0.60
SEMANTIC_NULL_THRESHOLD = 0.05
RENAME_HINT_CUTOFF = 0.6


def compute_jaccard_similarity(cols_a: list[str], cols_b: list[str]) -> float:
    set_a = {c.strip().lower() for c in cols_a if c.strip()}
    set_b = {c.strip().lower() for c in cols_b if c.strip()}
    if not set_a and not set_b:
        return 1.0
    union = set_a | set_b
    if not union:
        return 0.0
    return round(len(set_a & set_b) / len(union), 4)


def suggest_renames(missing: list[str], added: list[str]) -> dict[str, str]:
    """
    Pairs each missing column with its closest new column by name, one-to-one.
    These are hints for the patch prompt and the diff UI, not decisions.
    """
    by_norm = {c.strip().lower(): c for c in added}
    hints: dict[str, str] = {}
    for col in missing:
        matches = difflib.get_close_matches(
            col.strip().lower(), list(by_norm), n=1, cutoff=RENAME_HINT_CUTOFF
        )
        if matches:
            hints[col] = by_norm.pop(matches[0])
    return hints


def detect_structural_drift(
    incoming_columns: list[str],
    existing_specs: list[dict[str, Any]],
) -> DriftReport | None:
    """
    Compares incoming header names against active specs for the same client.
    `existing_specs` items should contain: {"id": UUID, "version": int, "source_columns": list[str]}.
    Returns the highest-similarity DriftReport if similarity >= 0.60, else None.
    """
    best_match: dict[str, Any] | None = None
    best_sim = 0.0

    for spec in existing_specs:
        sim = compute_jaccard_similarity(incoming_columns, spec["source_columns"])
        if sim >= STRUCTURAL_SIMILARITY_THRESHOLD and sim > best_sim:
            best_sim = sim
            best_match = spec

    if best_match is None:
        return None

    incoming_norm = {c.strip().lower(): c for c in incoming_columns}
    existing_norm = {c.strip().lower(): c for c in best_match["source_columns"]}

    missing = [existing_norm[k] for k in sorted(existing_norm.keys() - incoming_norm.keys())]
    added = [incoming_norm[k] for k in sorted(incoming_norm.keys() - existing_norm.keys())]

    return DriftReport(
        drift_type="STRUCTURAL",
        rename_candidates=suggest_renames(missing, added),
        matched_spec_id=UUID(str(best_match["id"])),
        matched_spec_version=int(best_match["version"]),
        jaccard_similarity=best_sim,
        missing_columns=missing,
        new_columns=added,
    )


MONITORED_FIELDS = REQUIRED_PO_FIELDS | {"expected_delivery_date"}


def blocking_failures(compilation: CompilationResult) -> dict[str, dict[str, Any]]:
    """
    Coercion failures large enough to count as semantic drift: over 5% of a
    monitored field's non-empty values fail to convert. Upload uses this to
    quarantine a batch; approval uses it to refuse a mapping that the very next
    upload of the same file would quarantine.
    """
    return {
        target: info
        for target, info in compilation.coercion_failures.items()
        if target in MONITORED_FIELDS and info["failed_pct"] > SEMANTIC_NULL_THRESHOLD
    }


def describe_blocking(failures: dict[str, dict[str, Any]]) -> str:
    return "; ".join(
        f"'{t}' (from '{i['source_col']}'): {i['failed_pct']:.0%} of values can't be converted, e.g. {i['sample_failed_values'][:2]}"
        for t, i in sorted(failures.items())
    )


def detect_semantic_drift(
    spec_id: UUID,
    spec_version: int,
    spec_payload: MappingSpecPayload,
    compilation: CompilationResult,
    profile: FileProfile,
) -> DriftReport | None:
    """
    Flags a batch whose headers still match the spec, but where the spec now turns
    > 5% of rows' non-empty raw values into nulls in a monitored field (for example,
    the upstream ERP switched dates from YYYY-MM-DD to DD/MM/YYYY).

    Only *newly introduced* nulls count: cells that were already empty in the raw
    file are not drift, so the threshold applies to coercion failures alone.
    """
    profile_by_col = {c.column_name: c for c in profile.columns}
    failing_fields: dict[str, Any] = {}

    for target, info in blocking_failures(compilation).items():
        source_profile = profile_by_col.get(info["source_col"])
        failing_fields[target] = {
            "source_col": info["source_col"],
            "newly_null_pct": info["failed_pct"],
            "post_coercion_null_pct": compilation.field_null_rates.get(target),
            "raw_null_pct": source_profile.null_pct if source_profile else None,
            "threshold": SEMANTIC_NULL_THRESHOLD,
            "sample_raw_values": info["sample_failed_values"],
        }

    if not failing_fields:
        return None

    return DriftReport(
        drift_type="SEMANTIC",
        matched_spec_id=spec_id,
        matched_spec_version=spec_version,
        failing_fields=failing_fields,
    )
