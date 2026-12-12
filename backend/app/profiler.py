import csv
import hashlib
import io
import json
import re
from pathlib import Path
import polars as pl
from backend.app.schemas import ColumnProfile, FileProfile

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
                sample_values=distinct_samples[:5],
            )
        )

    profile = FileProfile(
        header_row_index=header_row_idx,
        header_fingerprint=fingerprint,
        row_count=row_count,
        columns=col_profiles,
    )
    return df, profile