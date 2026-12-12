import pymupdf  # replaces deprecated `import fitz`
from backend.app.llm_client import nim_client
from backend.app.schemas import ExtractedInvoice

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


def _inspect_pdf(pdf_bytes: bytes) -> tuple[str, list[bytes], bool]:
    """
    Opens PDF bytes with PyMuPDF, extracts text per page, and determines whether
    to use text extraction or rasterize pages to 200 DPI PNGs for vision extraction.
    Returns (combined_text, png_pages, used_vision).
    """
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        page_count = max(len(doc), 1)
        page_texts: list[str] = []
        for idx, page in enumerate(doc):
            txt = page.get_text("text").strip()
            page_texts.append(f"--- PAGE {idx + 1} ---\n{txt}")

        combined_text = "\n\n".join(page_texts)
        total_chars = sum(len(p.get_text("text").strip()) for p in doc)
        avg_chars = total_chars / page_count

        if avg_chars >= MIN_CHARS_PER_PAGE:
            return combined_text, [], False

        png_pages: list[bytes] = []
        for page in doc[:MAX_VISION_PAGES]:
            pix = page.get_pixmap(dpi=200)
            png_pages.append(pix.tobytes("png"))

        return combined_text, png_pages, True
    finally:
        doc.close()


async def extract_invoice_from_pdf(pdf_bytes: bytes) -> tuple[ExtractedInvoice, str]:
    """
    Extracts structured invoice fields from raw PDF bytes.
    Returns (ExtractedInvoice, extraction_mode) where extraction_mode is 'TEXT' or 'VISION'.
    """
    combined_text, png_pages, used_vision = _inspect_pdf(pdf_bytes)

    if not used_vision:
        extracted = await nim_client.generate_structured(
            system_prompt=INVOICE_EXTRACTION_PROMPT,
            user_prompt=f"Extract structured invoice data from the following PDF text:\n\n{combined_text}",
            response_model=ExtractedInvoice,
        )
        return extracted, "TEXT"

    extracted = await nim_client.extract_from_images(
        system_prompt=INVOICE_EXTRACTION_PROMPT,
        user_prompt="Extract structured invoice data from these scanned invoice page images.",
        png_pages=png_pages,
        response_model=ExtractedInvoice,
    )
    return extracted, "VISION"