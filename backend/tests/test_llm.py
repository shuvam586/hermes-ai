import asyncio
import json

import httpx
import pytest
from openai import APIConnectionError, BadRequestError, InternalServerError, RateLimitError
from pydantic import ValidationError

from backend.app import llm
from backend.app.config import Settings
from backend.app.erp import profile_erp_file
from backend.app.llm import _sanitize_spec, provider_profile, strict_json_schema
from backend.app.models import ColumnMapping, ExtractedInvoice, MappingSpecPayload, TransformOp


# ---------------------------------------------------------------- provider profiles

BASE = {
    "DATABASE_URL": "postgresql+asyncpg://x",
    "SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "k",
}


def _settings(**kw) -> Settings:
    # _env_file=None: build from these values only, not the developer's .env
    return Settings(_env_file=None, **BASE, **kw)


def test_gemini_is_the_default_provider(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    p = provider_profile(_settings(GEMINI_API_KEY="g"))
    assert p.name == "gemini" and p.max_retries == 6


def test_nim_profile():
    p = provider_profile(_settings(LLM_PROVIDER="nim", NVIDIA_API_KEY="nv"))
    assert p.name == "nim" and p.api_key == "nv" and p.max_retries == 2


def test_gemini_profile_uses_its_own_models():
    p = provider_profile(_settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="g", GEMINI_TEXT_MODEL="gm-text"))
    assert (p.name, p.api_key, p.text_model) == ("gemini", "g", "gm-text")
    assert "generativelanguage.googleapis.com" in p.base_url


def test_only_the_chosen_providers_key_is_required(monkeypatch):
    for var in ("NVIDIA_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(var, raising=False)  # CI sets dummy keys in the environment
    _settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="g")  # no NVIDIA key needed
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        _settings(LLM_PROVIDER="gemini", NVIDIA_API_KEY="nv")
    with pytest.raises(ValidationError, match="NVIDIA_API_KEY"):
        _settings(LLM_PROVIDER="nim")
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        _settings()  # the default provider is Gemini


# ---------------------------------------------------------------- strict JSON schema

def _objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            yield node
        for v in node.values():
            yield from _objects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _objects(v)


def test_every_object_requires_all_properties_and_forbids_extras():
    for model in (ExtractedInvoice, MappingSpecPayload):
        schema = strict_json_schema(model)
        objects = list(_objects(schema))
        assert len(objects) >= 2  # root + nested line item / column mapping
        for obj in objects:
            assert obj["required"] == list(obj["properties"])
            assert obj["additionalProperties"] is False


def test_refs_are_inlined_and_defaults_dropped():
    text = json.dumps(strict_json_schema(ExtractedInvoice))
    assert "$ref" not in text and "$defs" not in text
    assert '"default"' not in text
    assert "line_items" in strict_json_schema(ExtractedInvoice)["required"]


# ---------------------------------------------------------------- ERP mapping drafts

def test_llm_draft_never_takes_the_unit_from_the_quantity_column():
    _, profile = profile_erp_file(b"PO,SKU,QTY\nPO-1,S1,100\n", "f.csv")
    spec = MappingSpecPayload(column_mappings=[
        ColumnMapping(target_field="ordered_qty", source_col="QTY", transforms=[TransformOp(op="to_decimal")], confidence=1),
        ColumnMapping(target_field="unit_of_measure", source_col="QTY", confidence=0.4),
    ])
    unit = next(m for m in _sanitize_spec(spec, profile).column_mappings if m.target_field == "unit_of_measure")
    assert (unit.source_col, unit.constant_value) == (None, "EA")


# ---------------------------------------------------------------- PDF extraction

REQ = httpx.Request("POST", "https://nim.example/v1/chat/completions")


def _status_error(cls, code: int):
    return cls("boom", response=httpx.Response(code, request=REQ), body=None)


def _box(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def test_rows_from_boxes_rebuilds_table_rows_left_to_right():
    # Boxes arrive out of order and with a few pixels of vertical jitter,
    # as OCR returns them for a table row
    boxes = [_box(900, 470, 950, 490), _box(250, 466, 330, 486), _box(200, 469, 215, 489),
             _box(220, 276, 300, 296), _box(420, 278, 520, 298)]
    texts = ["5", "SKU-901", "1", "Bill No.", "NP-2202"]
    assert llm.rows_from_boxes(boxes, texts) == ["Bill No. | NP-2202", "1 | SKU-901 | 5"]


def test_rows_from_boxes_empty():
    assert llm.rows_from_boxes([], []) == []


@pytest.mark.parametrize(
    "exc, expected",
    [
        (_status_error(InternalServerError, 503), True),   # e.g. NIM's content screening outage
        (_status_error(RateLimitError, 429), True),
        (APIConnectionError(request=REQ), True),          # also covers timeouts
        (_status_error(BadRequestError, 400), False),     # about this request: don't hide it
        (ValueError("bad JSON from the model"), False),
    ],
)
def test_vision_unavailable(exc, expected):
    assert llm.vision_unavailable(exc) is expected


def _scanned(monkeypatch, vision_error: Exception | None, ocr_enabled: bool = True, text_pages=()):
    """Wires extract_invoice_from_pdf to fakes around one scanned page; returns the calls it made."""
    calls: list[str] = []
    invoice = ExtractedInvoice(invoice_number="NP-2202", extraction_confidence=0.9)

    pages = llm.PdfPages(text_pages=list(text_pages), scanned_pages=[(2, b"png")])
    monkeypatch.setattr(llm, "_inspect_pdf", lambda _b: pages)

    async def fake_vision(**kw):
        calls.append("vision" + (":with-text" if "PAGE 1" in kw["user_prompt"] else ""))
        if vision_error:
            raise vision_error
        return invoice

    async def fake_text(**kw):
        calls.append("text:" + kw["user_prompt"].split(":\n\n", 1)[1].replace("\n", " / "))
        return invoice

    async def fake_ocr(scanned):
        calls.append(f"ocr:{len(scanned)}")
        return [(n, "Bill No. | NP-2202") for n, _ in scanned]

    monkeypatch.setattr(llm.llm_client, "extract_from_images", fake_vision)
    monkeypatch.setattr(llm.llm_client, "generate_structured", fake_text)
    monkeypatch.setattr(llm, "ocr_pages", fake_ocr)
    monkeypatch.setattr(llm.get_settings(), "OCR_FALLBACK", ocr_enabled)
    return calls


def test_scanned_pdf_uses_vision_when_it_works(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=None)
    result = asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert result.mode == "VISION" and calls == ["vision"]


def test_vision_outage_falls_back_to_local_ocr(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=_status_error(InternalServerError, 503))
    result = asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert result.mode == "OCR" and result.invoice.invoice_number == "NP-2202"
    assert calls == ["vision", "ocr:1", "text:--- PAGE 2 --- / Bill No. | NP-2202"]


def test_mixed_pdf_sends_text_pages_with_the_scans(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=None, text_pages=[(1, "INVOICE APX-1 ...")])
    asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert calls == ["vision:with-text"]


def test_mixed_pdf_ocr_fallback_keeps_page_order(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=_status_error(InternalServerError, 503), text_pages=[(1, "INVOICE APX-1")])
    asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert calls[-1] == "text:--- PAGE 1 --- / INVOICE APX-1 /  / --- PAGE 2 --- / Bill No. | NP-2202"


def test_request_errors_are_not_masked_by_the_fallback(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=_status_error(BadRequestError, 400))
    with pytest.raises(BadRequestError):
        asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert calls == ["vision"]


def test_fallback_can_be_switched_off(monkeypatch):
    calls = _scanned(monkeypatch, vision_error=_status_error(InternalServerError, 503), ocr_enabled=False)
    with pytest.raises(InternalServerError):
        asyncio.run(llm.extract_invoice_from_pdf(b"%PDF"))
    assert calls == ["vision"]


def _pdf(pages: list[str]) -> bytes:
    """Builds a PDF; "scan" makes an image-only page, anything else a text page with that text."""
    import pymupdf
    doc = pymupdf.open()
    for kind in pages:
        page = doc.new_page()
        if kind == "scan":
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
            pix.clear_with(200)
            page.insert_image(page.rect, stream=pix.tobytes("png"))
        else:
            page.insert_text((72, 72), kind)
    return doc.tobytes()


LONG = "Invoice APX-2026-410 PO-1002 SKU-202 HDPE Granules qty 100 rate 1250.00 total 147500.00 " * 3


def test_pages_are_classified_one_by_one():
    pages = llm._inspect_pdf(_pdf([LONG, "scan", "Thank you"]))
    assert [n for n, _ in pages.text_pages] == [1, 3]       # a short text page is still text
    assert [n for n, _ in pages.scanned_pages] == [2]
    assert pages.skipped_pages == []


def test_scans_past_the_limit_are_reported_not_dropped():
    pages = llm._inspect_pdf(_pdf(["scan"] * (llm.MAX_VISION_PAGES + 2)))
    assert len(pages.scanned_pages) == llm.MAX_VISION_PAGES
    assert pages.skipped_pages == [llm.MAX_VISION_PAGES + 1, llm.MAX_VISION_PAGES + 2]
