"""Field-level diff between a raw extraction and an operator-corrected invoice."""
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

HEADER_FIELDS = (
    "invoice_number",
    "vendor_name",
    "vendor_tax_id",
    "po_number",
    "invoice_date",
    "currency",
    "subtotal",
    "tax_amount",
    "total_amount",
)
LINE_FIELDS = ("sku", "description", "qty", "unit_price", "line_total")
NUMERIC_FIELDS = {"subtotal", "tax_amount", "total_amount", "qty", "unit_price", "line_total"}


@dataclass
class FieldCorrection:
    field_path: str
    extracted_value: Any
    corrected_value: Any


def as_dict(value: Any) -> dict[str, Any]:
    """JSONB may arrive as a dict or as a JSON string depending on the driver codec."""
    if isinstance(value, str):
        return json.loads(value)
    return dict(value or {})


def _norm(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in NUMERIC_FIELDS:
        try:
            return Decimal(str(value)).normalize()
        except InvalidOperation:
            return str(value).strip()
    text = str(value).strip()
    return text or None


def _differs(name: str, a: Any, b: Any) -> bool:
    return _norm(name, a) != _norm(name, b)


def diff_extraction(raw: dict[str, Any], corrected: dict[str, Any]) -> list[FieldCorrection]:
    """
    Compares header fields and line items position by position. Numbers compare by
    value ("145000" equals "145000.00"), text ignores surrounding whitespace.
    A line present on only one side is recorded as a whole-line correction.
    """
    out: list[FieldCorrection] = []

    for name in HEADER_FIELDS:
        if _differs(name, raw.get(name), corrected.get(name)):
            out.append(FieldCorrection(name, raw.get(name), corrected.get(name)))

    raw_lines = raw.get("line_items") or []
    corr_lines = corrected.get("line_items") or []
    for idx in range(max(len(raw_lines), len(corr_lines))):
        r = raw_lines[idx] if idx < len(raw_lines) else None
        c = corr_lines[idx] if idx < len(corr_lines) else None
        if r is None or c is None:
            out.append(FieldCorrection(f"line_items[{idx}]", r, c))
            continue
        for name in LINE_FIELDS:
            if _differs(name, r.get(name), c.get(name)):
                out.append(FieldCorrection(f"line_items[{idx}].{name}", r.get(name), c.get(name)))

    return out


EXTRACTION_ERROR = "EXTRACTION_ERROR"
DOCUMENT_ERROR = "DOCUMENT_ERROR"


def classify_corrections(
    corrections: list[FieldCorrection], document_error_fields: list[str]
) -> tuple[list[tuple[FieldCorrection, str]], list[str]]:
    """
    Tags each correction EXTRACTION_ERROR (the model misread the PDF) or
    DOCUMENT_ERROR (the PDF itself was wrong, e.g. vendor arithmetic), from the
    field paths the operator marked. A marked path covers itself and anything
    beneath it, so "line_items[0]" marks every field of that line.
    Returns (tagged corrections, marked paths that matched no correction).
    """
    marked = [p.strip() for p in document_error_fields if p.strip()]

    def is_marked(path: str) -> bool:
        return any(path == m or path.startswith(m + ".") for m in marked)

    tagged = [(c, DOCUMENT_ERROR if is_marked(c.field_path) else EXTRACTION_ERROR) for c in corrections]
    unmatched = [
        m for m in marked
        if not any(c.field_path == m or c.field_path.startswith(m + ".") for c in corrections)
    ]
    return tagged, unmatched
