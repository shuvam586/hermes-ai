import json
from backend.app.llm_client import nim_client
from backend.app.schemas import DriftReport, FileProfile, MappingSpecPayload

CANONICAL_SCHEMA_DESCRIPTION = """
Target Canonical Purchase Order Schema (`canonical_purchase_orders`):
- `po_number` (TEXT, REQUIRED): Unique Purchase Order identifier (e.g., PO-1001, EBELN).
- `vendor_name` (TEXT, REQUIRED): Supplier or vendor company name.
- `sku` (TEXT, REQUIRED): Item / material code or SKU (e.g., MATNR, ITEM_CODE).
- `description` (TEXT, OPTIONAL): Item text description.
- `ordered_qty` (NUMERIC, REQUIRED): Quantity ordered in base units (convert grams/milligrams to KG using `multiply` if column header/samples indicate grams).
- `unit_of_measure` (TEXT, OPTIONAL, default 'EA'): Unit code (e.g., EA, KG, BOX, NOS). Use `constant_value` if absent.
- `unit_price` (NUMERIC, REQUIRED): Net price per unit. Strip currency symbols (₹, $, Rs., INR) and commas before `to_decimal`.
- `currency` (TEXT, OPTIONAL, default 'INR'): 3-letter ISO currency code (INR, USD, EUR). Use `constant_value` if absent.
- `expected_delivery_date` (DATE, OPTIONAL): Expected delivery date parsed via Python strptime format (e.g., '%d-%b-%y', '%d/%m/%Y', '%Y-%m-%d').

Allowed Transform Operations (`transforms` array executed sequentially):
- {"op": "trim"}
- {"op": "uppercase"}
- {"op": "strip_currency"}
- {"op": "remove_commas"}
- {"op": "to_decimal"}
- {"op": "multiply", "factor": <float>}
- {"op": "parse_date", "format": "<python_strptime_format>"}
"""

def _sanitize_spec(spec: MappingSpecPayload, profile: FileProfile) -> MappingSpecPayload:
    valid_cols = {c.column_name for c in profile.columns}
    for m in spec.column_mappings:
        if m.source_col not in valid_cols:
            m.source_col = None
            m.transforms = []
    return spec

async def draft_initial_mapping(profile: FileProfile) -> MappingSpecPayload:
    system_prompt = (
        "You are an expert enterprise data onboarding engineer. "
        "Map the profiled source ERP columns onto the canonical Purchase Order schema. "
        "Only map columns supported by the profile; use `constant_value` for missing optional fields like `currency` or `unit_of_measure`. "
        "Ensure every numeric field ends with `to_decimal` (or `multiply` after `to_decimal`), and every date field uses `parse_date` with an exact strptime format matching the sample values.\n\n"
        f"{CANONICAL_SCHEMA_DESCRIPTION}"
    )

    user_prompt = (
        "Infer a complete MappingSpecPayload for this ERP export profile:\n"
        f"{profile.model_dump_json(indent=2)}"
    )

    draft = await nim_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=MappingSpecPayload,
    )

    return _sanitize_spec(draft, profile)


async def draft_drift_patch(
    existing_spec: MappingSpecPayload,
    new_profile: FileProfile,
    drift_report: DriftReport,
) -> MappingSpecPayload:
    system_prompt = (
        "You are an automated schema-healing engine. An upstream ERP export drifted from its previously approved MappingSpec. "
        "Preserve all working column mappings from `existing_spec` and minimally patch ONLY the broken, renamed, or newly failing fields identified in `drift_report` using the updated `new_profile`.\n\n"
        f"{CANONICAL_SCHEMA_DESCRIPTION}"
    )

    user_prompt = json.dumps(
        {
            "existing_spec": existing_spec.model_dump(mode="json"),
            "drift_report": drift_report.model_dump(mode="json"),
            "new_profile": new_profile.model_dump(mode="json"),
        },
        indent=2,
    )

    draft = await nim_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=MappingSpecPayload,
    )

    return _sanitize_spec(draft, new_profile)