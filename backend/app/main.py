"""
The FastAPI app: CORS, /health, and every REST endpoint.

Uploads only store the file and queue it: they answer 202 with status QUEUED,
and the arq worker (backend/app/worker.py) does the processing. Poll
GET /onboarding/batches/{id} or GET /invoices/{id} for the result.
"""
import hashlib
import re
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import get_db, get_settings, release_connection, storage_service
from backend.app.erp import SpecCompileError, blocking_failures, compile_and_transform, describe_blocking, profile_erp_file
from backend.app.llm import llm_client
from backend.app.models import (
    AuditCorrection,
    Client,
    CreateClientRequest,
    IngestionBatch,
    Invoice,
    InvoiceLineItem,
    MappingSpec,
    ResolveInvoiceRequest,
    SpecRequest,
)
from backend.app.reconciler import (
    DOCUMENT_ERROR,
    HEADER_FIELDS,
    LINE_FIELDS,
    as_dict,
    classify_corrections,
    diff_extraction,
    refresh_po_status,
)
from backend.app.worker import (
    dropped_sample,
    elapsed_ms,
    enqueue,
    error_text,
    line_item_rows,
    lock_pos,
    redis_ok,
    upsert_purchase_orders,
)

settings = get_settings()
app = FastAPI(title=settings.APP_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict:
    """Each dependency is checked on its own; a failing one makes the status `degraded`, never a 500."""

    async def check(probe):
        try:
            return await probe()
        except Exception:
            return None

    async def db_probe():
        return (await db.execute(text("SELECT 1"))).scalar() == 1

    db_ok = bool(await check(db_probe))
    bucket_ok = bool(await check(storage_service.bucket_exists))
    available_ids = await check(llm_client.available_models)
    llm_ok = available_ids is not None
    available_ids = available_ids or set()
    queue_ok = bool(await check(redis_ok))

    return {
        "status": "ok" if (db_ok and bucket_ok and llm_ok and queue_ok) else "degraded",
        "llm_reachable": llm_ok,
        "postgres": db_ok,
        "storage_bucket": bucket_ok,
        "llm_provider": llm_client.provider,
        "text_model": llm_client.text_model,
        "text_model_available": llm_client.text_model in available_ids,
        "vision_model_available": llm_client.vision_model in available_ids,
        "redis": queue_ok,
    }


# ==============================================================================
# Upload checks: run before anything is stored, so a bad request is a clear 4xx
# and never leaves a file in Storage without a row
# ==============================================================================

ERP_EXTENSIONS = {".csv", ".xlsx", ".json"}


async def ensure_client(db: AsyncSession, client_id: UUID) -> None:
    if await db.get(Client, client_id) is None:
        raise HTTPException(status_code=404, detail="Client not found")


async def read_upload(file: UploadFile) -> bytes:
    """The file's bytes; 413 past MAX_UPLOAD_MB, 400 if empty."""
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"File is larger than {settings.MAX_UPLOAD_MB} MB")
    if not data:
        raise HTTPException(status_code=400, detail="File is empty")
    return data


def check_erp_file(filename: str) -> None:
    ext = Path(filename).suffix.lower()
    if ext not in ERP_EXTENSIONS:
        raise HTTPException(
            status_code=415, detail=f"Unsupported file type '{ext or filename}'; use CSV, XLSX or JSON"
        )


def check_pdf(data: bytes) -> None:
    if not data.lstrip()[:5].startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Not a PDF file")


def safe_filename(name: str | None, default: str) -> str:
    """The base name with anything but letters, digits, dot, dash and underscore replaced."""
    base = Path(name or "").name.strip() or default
    return re.sub(r"[^A-Za-z0-9._-]", "_", base)[:120]


async def queue_job(db: AsyncSession, row: IngestionBatch | Invoice, function: str, id_key: str) -> JSONResponse:
    """Enqueues the row's job and answers 202; if Redis is down, marks the row FAILED and answers 503."""
    try:
        await enqueue(function, str(row.id))
    except Exception as e:
        row.status, row.error = "FAILED", f"Could not queue: {error_text(e)}"
        await db.commit()
        raise HTTPException(status_code=503, detail=f"Job queue unavailable: {error_text(e)}")
    return JSONResponse(status_code=202, content={id_key: str(row.id), "status": "QUEUED"})


def _as_row(obj: Any, columns: tuple[str, ...]) -> dict[str, Any]:
    return {c: getattr(obj, c) for c in columns}


# ==============================================================================
# Clients
# ==============================================================================

CLIENT_COLUMNS = ("id", "name", "code", "created_at")


@app.get("/clients", tags=["Clients"])
async def list_clients(db: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    res = await db.execute(
        select(*(getattr(Client, c) for c in CLIENT_COLUMNS)).order_by(Client.created_at.desc())
    )
    return [dict(r) for r in res.mappings().all()]


@app.post("/clients", status_code=201, tags=["Clients"])
async def create_client(req: CreateClientRequest, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    client = Client(name=req.name.strip(), code=req.code.strip().upper())
    db.add(client)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail=f"Client code '{client.code}' already exists")
    await db.refresh(client)
    return _as_row(client, CLIENT_COLUMNS)


@app.delete("/clients/{client_id}", tags=["Clients"])
async def delete_client(client_id: UUID, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Delete a client and all its data (DB rows cascade; Storage files removed best-effort)."""
    client = await db.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")

    batch_paths = (
        await db.execute(select(IngestionBatch.storage_path).where(IngestionBatch.client_id == client_id))
    ).scalars().all()
    invoice_paths = (
        await db.execute(select(Invoice.storage_path).where(Invoice.client_id == client_id))
    ).scalars().all()
    paths = [p for p in [*batch_paths, *invoice_paths] if p]

    code = client.code
    await db.delete(client)  # FK cascades: specs, batches, purchase orders, invoices (+ lines/corrections)
    await db.commit()

    removed = 0
    if paths:
        try:
            removed = await storage_service.remove_files(paths)
        except Exception:
            removed = 0  # DB is already consistent; orphaned files are harmless clutter
    return {"id": str(client_id), "code": code, "storage_files_found": len(paths), "storage_files_removed": removed}


# ==============================================================================
# Onboarding: ERP batches and mapping specs
# ==============================================================================

BATCH_LIST_COLUMNS = (
    "id", "client_id", "spec_id", "original_filename", "header_fingerprint", "status", "error",
    "drift_report", "draft_spec", "rows_total", "rows_loaded", "execution_ms", "compile_ms", "created_at",
    "dropped_rows",
)


@app.post("/onboarding/upload", status_code=202, tags=["Onboarding"])
async def upload_erp_batch(
    client_id: UUID = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """
    Stores the raw file, creates the batch row as QUEUED and enqueues it.
    Answers 202; poll GET /onboarding/batches/{id} for the result.
    """
    filename = safe_filename(file.filename, "upload.csv")
    check_erp_file(filename)
    raw_bytes = await read_upload(file)
    await ensure_client(db, client_id)
    batch_id = uuid4()
    storage_path = f"erp-batches/{client_id}/{batch_id}_{filename}"

    # Persist the raw file in Supabase Storage for replay (worker, preview, approve)
    await release_connection(db)
    await storage_service.upload_bytes(
        path=storage_path,
        data=raw_bytes,
        content_type=file.content_type or "application/octet-stream",
    )

    batch = IngestionBatch(
        id=batch_id,
        client_id=client_id,
        storage_path=storage_path,
        original_filename=filename,
        status="QUEUED",
    )
    db.add(batch)
    await db.commit()
    return await queue_job(db, batch, "process_erp_batch", "batch_id")


@app.post("/onboarding/specs/preview", tags=["Onboarding"])
async def preview_spec(req: SpecRequest, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    batch = await db.get(IngestionBatch, req.batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    await release_connection(db)
    raw_bytes = await storage_service.download_bytes(batch.storage_path)
    df, profile = profile_erp_file(raw_bytes, batch.original_filename)
    try:
        preview = compile_and_transform(df, req.spec_payload, limit=20)
    except SpecCompileError as e:
        # The spec is the problem, not the server: 422 with the field to fix
        raise HTTPException(status_code=422, detail=f"This mapping can't run: {e}") from e

    return {
        "profile": profile.model_dump(mode="json"),
        "preview_rows": preview.valid_rows,
        "coercion_warnings": preview.coercion_warnings,
        "invalid_sample_count": len(preview.invalid_rows),
        # Rows a required field turned null in; the studio shows them so the
        # operator sees what the spec would drop
        "invalid_rows": preview.invalid_rows,
        "field_null_rates": preview.field_null_rates,
        # Fields whose conversion failures would block approval (see blocking_failures)
        "blocking_fields": sorted(blocking_failures(preview)),
    }


@app.post("/onboarding/specs/approve", tags=["Onboarding"])
async def approve_spec_and_execute(req: SpecRequest, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    t0 = time.perf_counter()
    batch = await db.get(IngestionBatch, req.batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if batch.status in ("QUEUED", "PROCESSING", "FAILED"):
        raise HTTPException(status_code=409, detail=f"Batch is {batch.status}; there is no draft to approve")

    client_id = batch.client_id
    fp = batch.header_fingerprint

    # Replay the stored raw file from Supabase Storage
    await release_connection(db)
    raw_bytes = await storage_service.download_bytes(batch.storage_path)
    t_profile = time.perf_counter()
    df, profile = profile_erp_file(raw_bytes, batch.original_filename)
    profile_s = time.perf_counter() - t_profile

    # Compile before writing anything: a spec that can't run is refused, and no
    # version is saved or deactivated for it
    t_compile = time.perf_counter()
    try:
        compilation = compile_and_transform(df, req.spec_payload)
    except SpecCompileError as e:
        raise HTTPException(status_code=422, detail=f"This mapping can't run: {e}") from e
    compile_ms = round((profile_s + time.perf_counter() - t_compile) * 1000, 2)
    # A mapping the next upload of this file would quarantine as drift isn't approvable
    blocking = blocking_failures(compilation)
    if blocking:
        raise HTTPException(status_code=422, detail=f"Fix the conversions before approving: {describe_blocking(blocking)}")

    # Next version for this (client, fingerprint); deactivate the previous active spec(s)
    max_version = (
        await db.execute(
            select(func.coalesce(func.max(MappingSpec.version), 0)).where(
                MappingSpec.client_id == client_id, MappingSpec.header_fingerprint == fp
            )
        )
    ).scalar_one()
    next_version = int(max_version) + 1

    await db.execute(
        update(MappingSpec)
        .where(
            MappingSpec.client_id == client_id,
            MappingSpec.header_fingerprint == fp,
            MappingSpec.is_active.is_(True),
        )
        .values(is_active=False)
    )
    if batch.spec_id:
        # The drifted-from spec (a different fingerprint) is superseded too
        await db.execute(
            update(MappingSpec).where(MappingSpec.id == batch.spec_id).values(is_active=False)
        )

    new_spec = MappingSpec(
        id=uuid4(),
        client_id=client_id,
        version=next_version,
        header_fingerprint=fp,
        source_columns=[c.column_name for c in profile.columns],
        spec_payload=req.spec_payload.model_dump(mode="json"),
        is_active=True,
    )
    db.add(new_spec)
    try:
        await db.flush()
    except IntegrityError:
        # Another approval of this file took the same version number first
        await db.rollback()
        raise HTTPException(status_code=409, detail="This mapping was just approved by another request; reload the batch.")

    # Load the compiled rows
    loaded = await upsert_purchase_orders(db, client_id, batch.id, compilation.valid_rows)
    request_ms = elapsed_ms(t0)

    batch.spec_id = new_spec.id
    batch.status = "COMPLETED"
    batch.error = None  # a draft error from upload no longer applies
    batch.dropped_rows = dropped_sample(compilation.invalid_rows)
    batch.rows_total = compilation.rows_total
    batch.rows_loaded = loaded
    batch.execution_ms = request_ms
    batch.compile_ms = compile_ms
    await db.commit()

    return {
        "batch_id": str(batch.id),
        "spec_id": str(new_spec.id),
        "version": next_version,
        "status": "COMPLETED",
        "rows_total": compilation.rows_total,
        "rows_loaded": loaded,
        "execution_ms": request_ms,
        "compile_ms": compile_ms,
    }


@app.get("/onboarding/batches", tags=["Onboarding"])
async def list_batches(
    client_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(*(getattr(IngestionBatch, c) for c in BATCH_LIST_COLUMNS))
    if client_id:
        stmt = stmt.where(IngestionBatch.client_id == client_id)
    stmt = stmt.order_by(IngestionBatch.created_at.desc()).limit(50)
    res = await db.execute(stmt)
    return [dict(r) for r in res.mappings().all()]


@app.get("/onboarding/batches/{batch_id}", tags=["Onboarding"])
async def get_batch(batch_id: UUID, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """One batch plus, for a drifted batch, the spec it drifted from (the diff's left side)."""
    batch = await db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    data = _as_row(batch, BATCH_LIST_COLUMNS)
    existing = await db.get(MappingSpec, batch.spec_id) if batch.spec_id else None
    data["existing_spec"] = existing.spec_payload if existing else None
    data["existing_spec_version"] = existing.version if existing else None
    return data


# ==============================================================================
# Invoices
# ==============================================================================

INVOICE_LIST_COLUMNS = (
    "id", "client_id", "invoice_number", "vendor_name", "po_number", "invoice_date", "currency",
    "total_amount", "extraction_confidence", "status", "discrepancies", "processing_ms", "created_at", "error",
    "extraction_mode",
)
INVOICE_DETAIL_COLUMNS = INVOICE_LIST_COLUMNS + (
    "file_hash", "storage_path", "vendor_tax_id", "subtotal", "tax_amount", "raw_extraction",
)
LINE_ITEM_COLUMNS = ("id", "sku", "description", "qty", "unit_price", "line_total")


@app.post("/invoices/upload", status_code=202, tags=["Invoices"])
async def upload_invoice(
    client_id: UUID = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    Stores the PDF, creates the invoice row as QUEUED and enqueues it. Answers 202;
    poll GET /invoices/{id} for the result. The exact same file again is answered
    from the existing row (200, `deduplicated`), unless that row FAILED.
    """
    pdf_bytes = await read_upload(file)
    check_pdf(pdf_bytes)
    await ensure_client(db, client_id)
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
    if existing and existing.status != "FAILED":
        return JSONResponse(status_code=200, content={
            "invoice_id": str(existing.id),
            "status": existing.status,
            "invoice_number": existing.invoice_number,
            "discrepancies": existing.discrepancies,
            "deduplicated": True,
        })

    if existing:
        # A failed invoice (provider outage, rate limit) is processed again on
        # re-upload; its PDF is already in Storage
        invoice = existing
        invoice.status, invoice.error = "QUEUED", None
        await db.commit()
    else:
        # 2. Store the PDF in Supabase Storage and create the row
        await release_connection(db)
        storage_path = f"invoices/{file_hash}.pdf"
        await storage_service.upload_bytes(
            path=storage_path,
            data=pdf_bytes,
            content_type="application/pdf",
        )
        invoice = Invoice(
            id=uuid4(),
            client_id=client_id,
            file_hash=file_hash,
            storage_path=storage_path,
            status="QUEUED",
        )
        db.add(invoice)
        try:
            await db.commit()
        except IntegrityError:
            # The same file arrived twice at once; the other request owns it
            await db.rollback()
            raise HTTPException(status_code=409, detail="This file is already being processed.")

    return await queue_job(db, invoice, "process_invoice", "invoice_id")


@app.get("/invoices", tags=["Invoices"])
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


@app.get("/invoices/{invoice_id}", tags=["Invoices"])
async def get_invoice_detail(invoice_id: UUID, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")

    items = (
        await db.execute(
            select(InvoiceLineItem)
            .where(InvoiceLineItem.invoice_id == invoice_id)
            .order_by(InvoiceLineItem.line_no.nulls_last())
        )
    ).scalars().all()
    signed_url = await storage_service.get_signed_url(inv.storage_path, expires_in=3600)

    data = _as_row(inv, INVOICE_DETAIL_COLUMNS)
    data["line_items"] = [_as_row(i, LINE_ITEM_COLUMNS) for i in items]
    data["signed_url"] = signed_url
    return data


@app.post("/invoices/{invoice_id}/resolve", tags=["Invoices"])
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
    if inv.status in ("QUEUED", "PROCESSING", "FAILED"):
        raise HTTPException(status_code=409, detail=f"Invoice is {inv.status}; there is no extraction to review")

    corrected = req.corrected_data
    # Same per-PO lock as invoice processing, so an invoice reconciled meanwhile
    # sees this decision's quantities
    await lock_pos(db, inv.client_id, [inv.po_number, corrected.po_number])

    # Record field-level diffs (header + line items) into audit_corrections
    corrections = diff_extraction(as_dict(inv.raw_extraction), corrected.model_dump(mode="json"))
    tagged, unmatched = classify_corrections(corrections, req.document_error_fields)
    if unmatched:
        raise HTTPException(
            status_code=400,
            detail=f"document_error_fields not among the corrected fields: {unmatched}",
        )
    # A second decision on the same invoice replaces the first one's corrections,
    # so they aren't counted twice in the accuracy metric
    await db.execute(delete(AuditCorrection).where(AuditCorrection.invoice_id == invoice_id))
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
    for field in HEADER_FIELDS:
        setattr(inv, field, getattr(corrected, field))

    # Replace stored line items with the corrected ones, so cumulative-quantity
    # checks on later invoices use what the operator approved.
    await db.execute(delete(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    db.add_all(line_item_rows(invoice_id, corrected.line_items))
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


# ==============================================================================
# Metrics
# ==============================================================================

@app.get("/metrics/summary", tags=["Metrics"])
async def get_metrics_summary(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv_res = await db.execute(
        text("""
            SELECT
                -- Decided invoices only: queued, in-progress and failed ones have no outcome yet
                COUNT(*) FILTER (WHERE status NOT IN ('QUEUED', 'PROCESSING', 'FAILED')) AS total_invoices,
                COUNT(*) FILTER (WHERE status = 'AUTO_APPROVED') AS auto_approved,
                COUNT(*) FILTER (WHERE status = 'NEEDS_REVIEW') AS needs_review,
                COALESCE(AVG(processing_ms), 0) AS avg_invoice_ms
            FROM invoices
        """)
    )
    inv_stats = inv_res.mappings().first() or {}

    batch_res = await db.execute(
        text("""
            SELECT
                COUNT(*) AS total_batches,
                COUNT(*) FILTER (WHERE status = 'COMPLETED') AS completed_batches,
                COUNT(*) FILTER (WHERE status = 'DRIFT_QUARANTINED') AS drift_quarantined,
                COUNT(*) FILTER (WHERE drift_report IS NOT NULL) AS drift_detected,
                COUNT(*) FILTER (WHERE drift_report IS NOT NULL AND status = 'COMPLETED') AS drift_recovered,
                -- Deterministic compile time (profile + Polars); batches from before
                -- compile_ms existed have NULL and are skipped by the percentile.
                COALESCE(
                    PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY compile_ms)
                    FILTER (WHERE status = 'COMPLETED' AND compile_ms IS NOT NULL),
                    0
                ) AS p50_compiled_batch_ms,
                COALESCE(
                    PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY compile_ms)
                    FILTER (WHERE status = 'COMPLETED' AND compile_ms IS NOT NULL),
                    0
                ) AS p95_compiled_batch_ms,
                -- Full processing time, including storage download and DB writes
                COALESCE(
                    PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY execution_ms)
                    FILTER (WHERE status = 'COMPLETED' AND spec_id IS NOT NULL),
                    0
                ) AS p50_batch_request_ms
            FROM ingestion_batches
        """)
    )
    batch_stats = batch_res.mappings().first() or {}

    corr_count = (await db.execute(text("SELECT COUNT(*) FROM audit_corrections"))).scalar() or 0

    # Field-level extraction accuracy over operator-resolved invoices: every header
    # and line-item field the operator saw, minus the ones the model misread.
    # Corrections marked DOCUMENT_ERROR (the PDF itself was wrong) don't count.
    acc_res = await db.execute(
        text("""
            SELECT
                COUNT(DISTINCT i.id) AS reviewed_invoices,
                COUNT(DISTINCT i.id) * :header_fields
                    + COUNT(li.id) * :line_fields AS fields_reviewed,
                (
                    SELECT COUNT(*) FROM audit_corrections ac
                    JOIN invoices ri ON ri.id = ac.invoice_id
                    WHERE ri.status IN ('APPROVED', 'REJECTED')
                      AND ac.correction_type = 'EXTRACTION_ERROR'
                ) AS fields_corrected,
                (
                    SELECT COUNT(*) FROM audit_corrections ac
                    JOIN invoices ri ON ri.id = ac.invoice_id
                    WHERE ri.status IN ('APPROVED', 'REJECTED')
                      AND ac.correction_type = 'DOCUMENT_ERROR'
                ) AS document_corrections
            FROM invoices i
            LEFT JOIN invoice_line_items li ON li.invoice_id = i.id
            WHERE i.status IN ('APPROVED', 'REJECTED')
        """),
        {"header_fields": len(HEADER_FIELDS), "line_fields": len(LINE_FIELDS)},
    )
    acc = acc_res.mappings().first() or {}
    fields_reviewed = int(acc.get("fields_reviewed") or 0)
    fields_corrected = int(acc.get("fields_corrected") or 0)
    accuracy_pct = (
        round(max(0.0, 1 - fields_corrected / fields_reviewed) * 100, 1) if fields_reviewed else None
    )
    total_inv = int(inv_stats.get("total_invoices") or 0)
    auto_app = int(inv_stats.get("auto_approved") or 0)

    return {
        "total_invoices": total_inv,
        "auto_approved_invoices": auto_app,
        "needs_review_invoices": int(inv_stats.get("needs_review") or 0),
        "auto_approval_rate_pct": round((auto_app / total_inv) * 100, 1) if total_inv else 0.0,
        "avg_invoice_ms": round(float(inv_stats.get("avg_invoice_ms") or 0), 1),
        "total_batches": int(batch_stats.get("total_batches") or 0),
        "completed_batches": int(batch_stats.get("completed_batches") or 0),
        "drift_events": int(batch_stats.get("drift_detected") or 0),
        "drift_quarantined_open": int(batch_stats.get("drift_quarantined") or 0),
        "drift_recoveries": int(batch_stats.get("drift_recovered") or 0),
        "p50_compiled_batch_ms": round(float(batch_stats.get("p50_compiled_batch_ms") or 0), 1),
        "p95_compiled_batch_ms": round(float(batch_stats.get("p95_compiled_batch_ms") or 0), 1),
        "p50_batch_request_ms": round(float(batch_stats.get("p50_batch_request_ms") or 0), 1),
        "audit_corrections_logged": int(corr_count),
        "reviewed_invoices": int(acc.get("reviewed_invoices") or 0),
        "field_extraction_accuracy_pct": accuracy_pct,
        "extraction_corrections": fields_corrected,
        "document_corrections": int(acc.get("document_corrections") or 0),
    }
