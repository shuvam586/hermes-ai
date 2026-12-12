import difflib
from typing import Any
from uuid import UUID
from backend.app.compiler import CompilationResult, REQUIRED_PO_FIELDS
from backend.app.schemas import DriftReport, FileProfile, MappingSpecPayload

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
    monitored_fields = REQUIRED_PO_FIELDS | {"expected_delivery_date"}
    profile_by_col = {c.column_name: c for c in profile.columns}
    failing_fields: dict[str, Any] = {}

    for target, info in compilation.coercion_failures.items():
        if target not in monitored_fields or info["failed_pct"] <= SEMANTIC_NULL_THRESHOLD:
            continue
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
