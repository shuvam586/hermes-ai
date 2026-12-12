import hashlib
import time
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.corrections import DOCUMENT_ERROR, as_dict, classify_corrections, diff_extraction
from backend.app.db import get_db, release_connection
from backend.app.extractor import extract_invoice_from_pdf
from backend.app.po_status import refresh_po_status
from backend.app.models import AuditCorrection, CanonicalPurchaseOrder, Invoice, InvoiceLineItem
from backend.app.reconciler import CanonicalPORecord, reconcile_invoice
from backend.app.schemas import ExtractedInvoice, ExtractedLineItem
from backend.app.storage import storage_service

router = APIRouter(prefix="/invoices", tags=["Invoices"])

INVOICE_LIST_COLUMNS = (
    "id", "client_id", "invoice_number", "vendor_name", "po_number", "invoice_date", "currency",
    "total_amount", "extraction_confidence", "status", "discrepancies", "processing_ms", "created_at",
)
INVOICE_DETAIL_COLUMNS = INVOICE_LIST_COLUMNS + (
    "file_hash", "storage_path", "vendor_tax_id", "subtotal", "tax_amount", "raw_extraction",
)
LINE_ITEM_COLUMNS = ("id", "sku", "description", "qty", "unit_price", "line_total")


class ResolveInvoiceRequest(BaseModel):
    decision: str  # 'APPROVED' or 'REJECTED'
    corrected_data: ExtractedInvoice
    reviewer_note: str | None = None
    # Field paths (e.g. "total_amount", "line_items[0].line_total") whose correction
    # fixes an error printed on the document itself, not a misread. These don't
    # count against extraction accuracy.
    document_error_fields: list[str] = []


def _norm_upper(value):
    """UPPER(TRIM(x)) for a column or a bound value, matching the expression indexes."""
    return func.upper(func.trim(value))


def _norm_lower(value):
    return func.lower(func.trim(value))


def _line_items(invoice_id: UUID, items: list[ExtractedLineItem]) -> list[InvoiceLineItem]:
    return [
        InvoiceLineItem(
            invoice_id=invoice_id,
            sku=item.sku,
            description=item.description,
            qty=item.qty,
            unit_price=item.unit_price,
            line_total=item.line_total,
        )
        for item in items
    ]


def _as_row(obj: Any, columns: tuple[str, ...]) -> dict[str, Any]:
    return {c: getattr(obj, c) for c in columns}


@router.post("/upload")
async def upload_invoice(
    client_id: UUID = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    t0 = time.perf_counter()
    pdf_bytes = await file.read()
    file_hash = hashlib.sha256(pdf_bytes).hexdigest()

    # 1. SHA-256 file idempotency check
    existing = (
        await db.execute(select(Invoice).where(Invoice.file_hash == file_hash))
    ).scalar_one_or_none()
    if existing and existing.client_id != client_id:
        # file_hash is globally unique; never hand one tenant's invoice to another
        raise HTTPException(
            status_code=409,
            detail="This exact file was already uploaded under a different client.",
        )
    if existing:
        return {
            "invoice_id": str(existing.id),
            "status": existing.status,
            "invoice_number": existing.invoice_number,
            "discrepancies": existing.discrepancies,
            "deduplicated": True,
        }

    # 2. Store PDF in Supabase Storage. Release the DB connection first: storage
    #    and LLM extraction can take a minute or more.
    await release_connection(db)
    storage_path = f"invoices/{file_hash}.pdf"
    await storage_service.upload_bytes(
        path=storage_path,
        data=pdf_bytes,
        content_type="application/pdf",
    )

    # 3. Hybrid Text / Vision Extraction via NIM
    extracted, extraction_mode = await extract_invoice_from_pdf(pdf_bytes)

    # 4. Query reconciliation context from Postgres
    is_dup = False
    if extracted.invoice_number and extracted.vendor_name:
        dup = await db.execute(
            select(Invoice.id)
            .where(
                Invoice.client_id == client_id,
                _norm_lower(Invoice.vendor_name) == _norm_lower(extracted.vendor_name),
                _norm_lower(Invoice.invoice_number) == _norm_lower(extracted.invoice_number),
            )
            .limit(1)
        )
        is_dup = dup.first() is not None

    po_rows: list[CanonicalPORecord] = []
    prior_qty_by_sku: dict[str, Decimal] = {}

    if extracted.po_number:
        po_key = _norm_upper(extracted.po_number)
        pos = (
            await db.execute(
                select(CanonicalPurchaseOrder).where(
                    CanonicalPurchaseOrder.client_id == client_id,
                    _norm_upper(CanonicalPurchaseOrder.po_number) == po_key,
                )
            )
        ).scalars().all()
        po_rows = [
            CanonicalPORecord(
                po_number=po.po_number,
                vendor_name=po.vendor_name,
                sku=po.sku,
                ordered_qty=Decimal(po.ordered_qty),
                unit_price=Decimal(po.unit_price),
                currency=po.currency,
                status=po.status,
            )
            for po in pos
        ]

        sku_key = _norm_upper(InvoiceLineItem.sku).label("sku_key")
        prior = await db.execute(
            select(sku_key, func.coalesce(func.sum(InvoiceLineItem.qty), 0).label("total_billed"))
            .join(Invoice, Invoice.id == InvoiceLineItem.invoice_id)
            .where(
                Invoice.client_id == client_id,
                _norm_upper(Invoice.po_number) == po_key,
                Invoice.status.in_(("AUTO_APPROVED", "APPROVED")),
            )
            .group_by(sku_key)
        )
        for r in prior.mappings().all():
            if r["sku_key"]:
                prior_qty_by_sku[r["sku_key"]] = Decimal(r["total_billed"])

    # 5. Deterministic 3-Way Reconciliation
    status, discrepancies = reconcile_invoice(
        invoice=extracted,
        po_rows=po_rows,
        previously_billed_qty_by_sku=prior_qty_by_sku,
        is_duplicate_invoice=is_dup,
    )

    invoice_id = uuid4()
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    discrepancy_json = [d.model_dump(mode="json") for d in discrepancies]

    db.add(Invoice(
        id=invoice_id,
        client_id=client_id,
        file_hash=file_hash,
        storage_path=storage_path,
        invoice_number=extracted.invoice_number,
        vendor_name=extracted.vendor_name,
        vendor_tax_id=extracted.vendor_tax_id,
        po_number=extracted.po_number,
        invoice_date=extracted.invoice_date,
        currency=extracted.currency,
        subtotal=extracted.subtotal,
        tax_amount=extracted.tax_amount,
        total_amount=extracted.total_amount,
        extraction_confidence=Decimal(str(extracted.extraction_confidence)),
        status=status,
        raw_extraction=extracted.model_dump(mode="json"),
        discrepancies=discrepancy_json,
        processing_ms=elapsed_ms,
    ))
    await db.flush()
    db.add_all(_line_items(invoice_id, extracted.line_items))
    if status == "AUTO_APPROVED":
        await db.flush()
        await refresh_po_status(db, client_id, [extracted.po_number])
    await db.commit()

    return {
        "invoice_id": str(invoice_id),
        "status": status,
        "extraction_mode": extraction_mode,
        "invoice_number": extracted.invoice_number,
        "po_number": extracted.po_number,
        "total_amount": str(extracted.total_amount) if extracted.total_amount is not None else None,
        "discrepancies": discrepancy_json,
        "processing_ms": elapsed_ms,
    }


@router.get("")
async def list_invoices(
    status: str | None = None,
    client_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(*(getattr(Invoice, c) for c in INVOICE_LIST_COLUMNS))
    if status:
        stmt = stmt.where(Invoice.status == status)
    if client_id:
        stmt = stmt.where(Invoice.client_id == client_id)
    stmt = stmt.order_by(Invoice.created_at.desc()).limit(100)
    res = await db.execute(stmt)
    return [dict(r) for r in res.mappings().all()]


@router.get("/{invoice_id}")
async def get_invoice_detail(
    invoice_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    inv = await db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")

    items = (
        await db.execute(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    ).scalars().all()
    signed_url = await storage_service.get_signed_url(inv.storage_path, expires_in=3600)

    data = _as_row(inv, INVOICE_DETAIL_COLUMNS)
    data["line_items"] = [_as_row(i, LINE_ITEM_COLUMNS) for i in items]
    data["signed_url"] = signed_url
    return data


@router.post("/{invoice_id}/resolve")
async def resolve_invoice(
    invoice_id: UUID,
    req: ResolveInvoiceRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if req.decision not in {"APPROVED", "REJECTED"}:
        raise HTTPException(status_code=400, detail="decision must be 'APPROVED' or 'REJECTED'")

    inv = await db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")

    corrected = req.corrected_data

    # Record field-level diffs (header + line items) into audit_corrections
    corrections = diff_extraction(as_dict(inv.raw_extraction), corrected.model_dump(mode="json"))
    tagged, unmatched = classify_corrections(corrections, req.document_error_fields)
    if unmatched:
        raise HTTPException(
            status_code=400,
            detail=f"document_error_fields not among the corrected fields: {unmatched}",
        )
    db.add_all(
        AuditCorrection(
            invoice_id=invoice_id,
            field_path=c.field_path,
            extracted_value=c.extracted_value,
            corrected_value=c.corrected_value,
            reviewer_note=req.reviewer_note,
            correction_type=correction_type,
        )
        for c, correction_type in tagged
    )

    previous_po = inv.po_number
    inv.status = req.decision
    for field in (
        "invoice_number", "vendor_name", "vendor_tax_id", "po_number", "invoice_date",
        "currency", "subtotal", "tax_amount", "total_amount",
    ):
        setattr(inv, field, getattr(corrected, field))

    # Replace stored line items with the corrected ones, so cumulative-quantity
    # checks on later invoices use what the operator approved.
    await db.execute(delete(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    db.add_all(_line_items(invoice_id, corrected.line_items))
    # Approving bills the PO; rejecting an earlier approval un-bills it. Refresh
    # both the old and the corrected PO in case the operator changed the number.
    await db.flush()
    await refresh_po_status(db, inv.client_id, [previous_po, inv.po_number])
    await db.commit()

    return {
        "invoice_id": str(invoice_id),
        "status": req.decision,
        "corrections_logged": len(corrections),
        "document_corrections": sum(t == DOCUMENT_ERROR for _, t in tagged),
    }
