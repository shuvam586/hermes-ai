"""
The only module that talks to an LLM provider.

  1. LLMClient: both providers (NVIDIA NIM, Google Gemini) are reached through the
     OpenAI SDK at their OpenAI-compatible endpoints. `LLM_PROVIDER` picks one;
     `ProviderProfile` holds what differs between them. Callers use `llm_client`
     and never see which provider is behind it.
  2. ERP mapping prompts: draft a MappingSpec for a new export format, or patch
     one after drift.
  3. PDF invoice extraction: text layer, vision model, or local OCR fallback.
"""
import asyncio
import base64
import copy
import json
import logging
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import median
from typing import Any, TypeVar

import pymupdf  # replaces deprecated `import fitz`
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, BadRequestError
from pydantic import BaseModel, ValidationError

from backend.app.config import Settings, get_settings
from backend.app.models import DriftReport, ExtractedInvoice, FileProfile, MappingSpecPayload

settings = get_settings()
log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


# ==============================================================================
# 1. Client
# ==============================================================================

@dataclass(frozen=True)
class ProviderProfile:
    name: str
    base_url: str
    api_key: str
    text_model: str
    vision_model: str
    max_retries: int = 2


def provider_profile(s: Settings) -> ProviderProfile:
    if s.LLM_PROVIDER == "gemini":
        return ProviderProfile(
            name="gemini",
            base_url=s.GEMINI_BASE_URL,
            api_key=s.GEMINI_API_KEY or "",
            text_model=s.GEMINI_TEXT_MODEL,
            vision_model=s.GEMINI_VISION_MODEL,
            max_retries=6,
        )
    return ProviderProfile(
        name="nim",
        base_url=s.NVIDIA_BASE_URL,
        api_key=s.NVIDIA_API_KEY or "",
        text_model=s.NIM_TEXT_MODEL,
        vision_model=s.NIM_VISION_MODEL,
    )


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """
    Pydantic's schema marks defaulted fields optional, so a model may legally omit
    them (NIM dropped `line_items` and `po_number` that way). Strict structured
    output needs every property required (nullable where allowed), no extra keys,
    and no $ref indirection.
    """
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]]))
        out = {k: walk(v) for k, v in node.items() if k not in ("default", "title")}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(schema)


def _strip_code_fence(content: str | None) -> str:
    raw = (content or "{}").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").strip()
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    return raw


class LLMClient:
    def __init__(self, profile: ProviderProfile | None = None) -> None:
        self.profile = profile or provider_profile(settings)
        self.client = AsyncOpenAI(
            base_url=self.profile.base_url,
            api_key=self.profile.api_key,
            # Fail a stalled request instead of the SDK default (600 s, 2 retries)
            timeout=settings.LLM_TIMEOUT_SECONDS,
            max_retries=settings.LLM_MAX_RETRIES if settings.LLM_MAX_RETRIES is not None else self.profile.max_retries,
        )
        self.provider = self.profile.name
        self.text_model = self.profile.text_model
        self.vision_model = self.profile.vision_model

    async def _structured_call(self, model: str, messages: list[dict], response_model: type[T]) -> T:
        """One retry when the reply doesn't validate (bad JSON, a value outside the schema)."""
        try:
            return await self._structured_call_once(model, messages, response_model)
        except ValidationError:
            return await self._structured_call_once(model, messages, response_model)

    async def _structured_call_once(self, model: str, messages: list[dict], response_model: type[T]) -> T:
        """
        Asks for JSON matching `response_model`, stepping down until the model
        accepts the request: strict json_schema, then non-strict json_schema, then
        the schema written into the prompt. Pydantic validates the result either way.
        """
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": strict_json_schema(response_model),
                "strict": True,
            },
        }
        try:
            response = await self.client.chat.completions.create(
                model=model, messages=messages, response_format=response_format, temperature=0.0
            )
        except BadRequestError:
            response_format["json_schema"].pop("strict", None)
            try:
                response = await self.client.chat.completions.create(
                    model=model, messages=messages, response_format=response_format, temperature=0.0
                )
            except BadRequestError:
                prompted = [dict(m) for m in messages]
                prompted[0]["content"] = (
                    f"{messages[0]['content']}\n\n"
                    "Return ONLY valid JSON conforming strictly to this JSON Schema:\n"
                    f"{json.dumps(response_model.model_json_schema())}"
                )
                response = await self.client.chat.completions.create(
                    model=model, messages=prompted, temperature=0.0
                )
        return response_model.model_validate_json(_strip_code_fence(response.choices[0].message.content))

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        model: str | None = None,
    ) -> T:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        return await self._structured_call(model or self.text_model, messages, response_model)

    async def extract_from_images(
        self,
        system_prompt: str,
        user_prompt: str,
        png_pages: list[bytes],
        response_model: type[T],
    ) -> T:
        user_content: list[dict] = [{"type": "text", "text": user_prompt}]
        for img_bytes in png_pages:
            b64 = base64.b64encode(img_bytes).decode("utf-8")
            user_content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        return await self._structured_call(self.vision_model, messages, response_model)

    async def available_models(self) -> set[str]:
        """Model ids the provider lists. Gemini prefixes them with `models/`; that's dropped."""
        page = await self.client.models.list()
        return {m.id.removeprefix("models/") for m in page.data}


llm_client = LLMClient()


# ==============================================================================
# 2. ERP mapping: draft a spec for a new format, patch one after drift
# ==============================================================================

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
- {"op": "parse_date", "format": "<python_strptime_format>"}  (if sample values mix formats, join them with '|', e.g. "%d-%b-%y|%d/%m/%Y")
"""


def _sanitize_spec(spec: MappingSpecPayload, profile: FileProfile) -> MappingSpecPayload:
    valid_cols = {c.column_name for c in profile.columns}
    for m in spec.column_mappings:
        if m.source_col not in valid_cols:
            m.source_col = None
            m.transforms = []
    # Models sometimes map the unit from the quantity column, loading "100" as a
    # unit; a unit never comes from the column that holds the quantity
    qty_cols = {m.source_col for m in spec.column_mappings if m.target_field == "ordered_qty" and m.source_col}
    for m in spec.column_mappings:
        if m.target_field == "unit_of_measure" and m.source_col in qty_cols:
            m.source_col, m.transforms = None, []
            m.constant_value = m.constant_value or "EA"
    return spec


async def draft_initial_mapping(profile: FileProfile) -> MappingSpecPayload:
    system_prompt = (
        "You are an expert enterprise data onboarding engineer. "
        "Map the profiled source ERP columns onto the canonical Purchase Order schema. "
        "Only map columns supported by the profile; use `constant_value` for missing optional fields like `currency` or `unit_of_measure`. "
        "Ensure every numeric field ends with `to_decimal` (or `multiply` after `to_decimal`), and every date field uses `parse_date` with an exact strptime format matching the sample values (several formats joined with '|' when the samples mix them).\n\n"
        f"{CANONICAL_SCHEMA_DESCRIPTION}"
    )

    user_prompt = (
        "Infer a complete MappingSpecPayload for this ERP export profile:\n"
        f"{profile.model_dump_json(indent=2)}"
    )

    draft = await llm_client.generate_structured(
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

    draft = await llm_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=MappingSpecPayload,
    )

    return _sanitize_spec(draft, new_profile)


# ==============================================================================
# 3. PDF invoice extraction: text layer, vision model, or local OCR fallback
# ==============================================================================

MIN_CHARS_PER_PAGE = 150
MAX_VISION_PAGES = 5

INVOICE_EXTRACTION_PROMPT = """
You are a high-precision financial document extraction engine.
Extract the invoice header fields and every line item into a JSON object matching this EXACT schema:

{
  "invoice_number": "string or null",
  "vendor_name": "string or null",
  "vendor_tax_id": "string or null",
  "po_number": "string or null",
  "invoice_date": "YYYY-MM-DD or null",
  "currency": "3-letter ISO code like INR or USD (default INR)",
  "subtotal": 0.00,
  "tax_amount": 0.00,
  "total_amount": 0.00,
  "extraction_confidence": 0.98,
  "line_items": [
    {
      "sku": "string or null",
      "description": "string or null",
      "qty": 0.0,
      "unit_price": 0.00,
      "line_total": 0.00
    }
  ]
}

Rules:
1. Use the EXACT JSON keys shown above (`invoice_number`, `vendor_name`, `po_number`, `subtotal`, `tax_amount`, `total_amount`, `extraction_confidence`, `line_items`).
2. Normalize `invoice_date` to ISO `YYYY-MM-DD`.
3. Return numeric quantities, unit prices, subtotal, tax_amount, and total_amount as clean numbers without currency symbols or thousands commas.
4. Preserve exact `po_number` and line-item `sku` codes as printed.
5. Set `extraction_confidence` between 0.0 and 1.0 reflecting legibility and completeness (use < 0.85 if key fields are blurry, ambiguous, or missing).
6. Never invent line items or numbers not present in the document.
"""


@dataclass
class PdfPages:
    """A PDF split page by page into text it carries and page images to read."""

    text_pages: list[tuple[int, str]] = field(default_factory=list)   # (page number, text)
    scanned_pages: list[tuple[int, bytes]] = field(default_factory=list)  # (page number, 200 DPI PNG)
    skipped_pages: list[int] = field(default_factory=list)            # scanned, past MAX_VISION_PAGES


def is_scanned_page(text: str, image_count: int) -> bool:
    """Little selectable text and an embedded image: a scan. A short text-only page is still text."""
    return len(text) < MIN_CHARS_PER_PAGE and image_count > 0


def _inspect_pdf(pdf_bytes: bytes) -> PdfPages:
    """
    Decides page by page: pages with a text layer are read as text, scanned pages
    are rendered to 200 DPI PNGs for the vision model (or OCR). A PDF mixing both,
    such as a typed invoice with a scanned delivery note, keeps every page. Scanned
    pages past MAX_VISION_PAGES are listed in `skipped_pages`, not silently dropped.
    """
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        pages = PdfPages()
        for idx, page in enumerate(doc):
            number = idx + 1
            text = page.get_text("text").strip()
            if not is_scanned_page(text, len(page.get_images())):
                pages.text_pages.append((number, text))
            elif len(pages.scanned_pages) < MAX_VISION_PAGES:
                pages.scanned_pages.append((number, page.get_pixmap(dpi=200).tobytes("png")))
            else:
                pages.skipped_pages.append(number)
        return pages
    finally:
        doc.close()


def _page_text(text_pages: list[tuple[int, str]]) -> str:
    return "\n\n".join(f"--- PAGE {n} ---\n{t}" for n, t in text_pages)


def vision_unavailable(exc: BaseException) -> bool:
    """True when the vision call failed because the provider is down or busy,
    not because of something about this document."""
    if isinstance(exc, APIConnectionError):  # includes timeouts
        return True
    return isinstance(exc, APIStatusError) and (exc.status_code >= 500 or exc.status_code == 429)


@lru_cache(maxsize=1)
def _ocr_engine() -> Any:
    # Imported lazily: loading the ONNX models takes a few seconds and ~100 MB,
    # and digital PDFs never need them.
    from rapidocr import RapidOCR

    engine = RapidOCR()
    logging.getLogger("RapidOCR").setLevel(logging.WARNING)
    return engine


_ocr_lock = threading.Lock()


def rows_from_boxes(boxes: list[Any], texts: list[str]) -> list[str]:
    """
    Rebuilds reading order from OCR boxes: groups boxes whose vertical centres
    are within half a line height into one row, then orders each row left to
    right. Cells are joined with " | " so table columns stay apart.
    """
    items = []
    for box, text in zip(boxes, texts):
        ys = [pt[1] for pt in box]
        xs = [pt[0] for pt in box]
        items.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), text))
    if not items:
        return []
    tolerance = median(h for _, _, h, _ in items) / 2
    items.sort(key=lambda it: it[0])
    rows: list[list[tuple]] = [[items[0]]]
    for it in items[1:]:
        row_y = sum(r[0] for r in rows[-1]) / len(rows[-1])
        if abs(it[0] - row_y) <= tolerance:
            rows[-1].append(it)
        else:
            rows.append([it])
    return [" | ".join(r[3] for r in sorted(row, key=lambda r: r[1])) for row in rows]


def _ocr_pages_sync(scanned: list[tuple[int, bytes]]) -> list[tuple[int, str]]:
    engine = _ocr_engine()
    pages = []
    with _ocr_lock:  # one engine, shared by worker jobs running in threads
        for number, png in scanned:
            result = engine(png)
            boxes = [] if result.boxes is None else list(result.boxes)
            pages.append((number, "\n".join(rows_from_boxes(boxes, list(result.txts or [])))))
    return pages


async def ocr_pages(scanned: list[tuple[int, bytes]]) -> list[tuple[int, str]]:
    """Local OCR of page images, as (page number, text); CPU-bound, so it runs off the event loop."""
    return await asyncio.to_thread(_ocr_pages_sync, scanned)


async def _extract_from_text(text: str, source: str) -> ExtractedInvoice:
    return await llm_client.generate_structured(
        system_prompt=INVOICE_EXTRACTION_PROMPT,
        user_prompt=f"Extract structured invoice data from the following {source}:\n\n{text}",
        response_model=ExtractedInvoice,
    )


@dataclass
class Extraction:
    invoice: ExtractedInvoice
    mode: str  # TEXT | VISION | OCR
    skipped_pages: list[int] = field(default_factory=list)


async def extract_invoice_from_pdf(pdf_bytes: bytes) -> Extraction:
    """
    Extracts structured invoice fields from raw PDF bytes. The mode says how:
      TEXT   - every page has a text layer; the text model reads it.
      VISION - some pages are scans; the vision model reads their images, with
               the text of any text pages alongside.
      OCR    - as VISION, but the vision model was unavailable: the scans were
               read with local OCR and everything went to the text model
               (settings.OCR_FALLBACK).
    """
    pages = _inspect_pdf(pdf_bytes)

    if not pages.scanned_pages:
        invoice = await _extract_from_text(_page_text(pages.text_pages), "PDF text")
        return Extraction(invoice, "TEXT")

    prompt = "Extract structured invoice data from these scanned invoice page images."
    if pages.text_pages:
        prompt += (
            " The document also has pages with a text layer; their text follows. "
            "Treat all pages as one document.\n\n" + _page_text(pages.text_pages)
        )
    try:
        invoice = await llm_client.extract_from_images(
            system_prompt=INVOICE_EXTRACTION_PROMPT,
            user_prompt=prompt,
            png_pages=[png for _, png in pages.scanned_pages],
            response_model=ExtractedInvoice,
        )
        return Extraction(invoice, "VISION", pages.skipped_pages)
    except Exception as exc:
        if not (get_settings().OCR_FALLBACK and vision_unavailable(exc)):
            raise
        log.warning("Vision model unavailable (%s); falling back to local OCR", str(exc)[:200])

    ocr = await ocr_pages(pages.scanned_pages)
    all_pages = sorted(pages.text_pages + ocr)  # back in page order
    invoice = await _extract_from_text(
        _page_text(all_pages), "text of an invoice; scanned pages were OCR'd, cells separated by |"
    )
    return Extraction(invoice, "OCR", pages.skipped_pages)
