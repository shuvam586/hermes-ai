"""
Background processing on Redis with arq. Run the worker from the repo root, next to the API:

    arq backend.app.worker.WorkerSettings

An upload route stores the file, creates its row as QUEUED and calls `enqueue`;
the worker then runs `process_erp_batch` or `process_invoice` on that row. A row
that is no longer QUEUED or PROCESSING (already done, or deleted with its client)
is skipped, so a repeated job is harmless. If processing raises, the row is marked
FAILED with the error, so a failed upload stays visible.
"""
import asyncio
import hashlib
import logging
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

import polars as pl
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import AsyncSessionLocal, engine, get_settings, release_connection, storage_service
from backend.app.erp import (
    SpecCompileError,
    compile_and_transform,
    detect_semantic_drift,
    detect_structural_drift,
    profile_erp_file,
)
from backend.app.llm import MAX_VISION_PAGES, draft_drift_patch, draft_initial_mapping, extract_invoice_from_pdf
from backend.app.models import (
    CanonicalPurchaseOrder,
    Discrepancy,
    ExtractedLineItem,
    IngestionBatch,
    Invoice,
    InvoiceLineItem,
    MappingSpec,
    MappingSpecPayload,
)
from backend.app.reconciler import CanonicalPORecord, reconcile_invoice, refresh_po_status

log = logging.getLogger(__name__)
settings = get_settings()


# ==============================================================================
# 1. Queue
# ==============================================================================

_pool: ArqRedis | None = None


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(settings.REDIS_URL)


async def get_pool() -> ArqRedis:
    global _pool
    if _pool is None:
        _pool = await create_pool(redis_settings())
    return _pool


async def enqueue(function: str, row_id: str) -> str:
    """
    Enqueues `function(row_id)`. The job id is derived from the row, so enqueueing
    the same row twice while the first job is pending or running is a no-op.
    """
    pool = await get_pool()
    job_id = f"{function}:{row_id}"
    await pool.enqueue_job(function, row_id, _job_id=job_id)
    return job_id


async def redis_ok() -> bool:
    try:
        return bool(await (await get_pool()).ping())
    except Exception:
        return False


# ==============================================================================
# 2. Shared helpers
# ==============================================================================

class UnreadableFile(ValueError):
    """The uploaded ERP file can't be read (empty, malformed, unsupported layout)."""


def parse_spec_payload(raw_payload: Any) -> MappingSpecPayload:
    if isinstance(raw_payload, str):
        return MappingSpecPayload.model_validate_json(raw_payload)
    return MappingSpecPayload.model_validate(raw_payload)


def elapsed_ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def error_text(e: BaseException) -> str:
    if isinstance(e, SpecCompileError):
        return f"The mapping can't run: {e}"[:2000]  # already a sentence an operator can act on
    if isinstance(e, UnreadableFile):
        return str(e)[:2000]
    return f"{type(e).__name__}: {e}"[:2000]


async def _mark_failed(db: AsyncSession, model: type, row_id: UUID, error: str) -> None:
    """Records a failure on a fresh transaction, whatever state the failed one left."""
    await db.rollback()
    row = await db.get(model, row_id)
    if row is not None:
        row.status = "FAILED"
        row.error = error
        await db.commit()


# ==============================================================================
# 3. ERP batches
# ==============================================================================

DROPPED_SAMPLE = 20


def dropped_sample(invalid_rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Up to 20 dropped rows as JSON-safe values (decimals and dates as text), or None if none were dropped."""
    if not invalid_rows:
        return None
    return [
        {k: (v if v is None or isinstance(v, (str, int, float, bool)) else str(v)) for k, v in row.items()}
        for row in invalid_rows[:DROPPED_SAMPLE]
    ]


def merge_repeated_lines(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    One row per (po_number, sku). ERP exports often list one ordered line several
    times, once per delivery date; Postgres can't upsert the same key twice in one
    INSERT, and the PO line is really their sum. Quantities are added, the earliest
    delivery date is kept, and the first row's other fields win.
    """
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (str(r["po_number"]), str(r["sku"]))
        if key not in merged:
            merged[key] = dict(r)
            continue
        m = merged[key]
        m["ordered_qty"] = m["ordered_qty"] + r["ordered_qty"]
        dates = [d for d in (m.get("expected_delivery_date"), r.get("expected_delivery_date")) if d is not None]
        m["expected_delivery_date"] = min(dates) if dates else None
    return list(merged.values())


async def upsert_purchase_orders(
    db: AsyncSession,
    client_id: UUID,
    batch_id: UUID,
    rows: list[dict[str, Any]],
) -> int:
    """Upserts the rows and returns how many source rows were loaded."""
    if not rows:
        return 0

    values = [
        {
            "client_id": client_id,
            "batch_id": batch_id,
            "po_number": str(r["po_number"]),
            "vendor_name": str(r["vendor_name"]),
            "sku": str(r["sku"]),
            "description": r.get("description"),
            "ordered_qty": r["ordered_qty"],
            "unit_of_measure": r.get("unit_of_measure") or "EA",
            "unit_price": r["unit_price"],
            "currency": r.get("currency") or "INR",
            "expected_delivery_date": r.get("expected_delivery_date"),
            "status": "OPEN",
        }
        for r in merge_repeated_lines(rows)
    ]
    stmt = pg_insert(CanonicalPurchaseOrder)
    stmt = stmt.on_conflict_do_update(
        index_elements=["client_id", "po_number", "sku"],
        set_={
            col: stmt.excluded[col]
            for col in (
                "batch_id", "vendor_name", "description", "ordered_qty", "unit_of_measure",
                "unit_price", "currency", "expected_delivery_date",
            )
        }
        | {"updated_at": func.now()},
    )
    await db.execute(stmt, values)
    # A re-ingested PO may change ordered_qty, which can open or close a line
    await refresh_po_status(db, client_id, {v["po_number"] for v in values})
    return len(rows)


def draft_error(df: pl.DataFrame, spec: MappingSpecPayload) -> str | None:
    """
    Tries an LLM draft on the first 20 rows. A draft Polars can't run is not a
    failed upload: the batch keeps the draft for the operator to fix, with the
    reason returned here (stored in batch.error) shown next to it.
    """
    try:
        compile_and_transform(df, spec, limit=20)
        return None
    except SpecCompileError as e:
        log.warning("Draft mapping can't run: %s", e)
        return f"The drafted mapping can't run: {e}"


async def _run_erp_batch(db: AsyncSession, batch: IngestionBatch) -> str:
    """Profiles the batch's file and runs it down one of three paths. Returns the new status."""
    t0 = time.perf_counter()
    client_id = batch.client_id
    batch.status = "PROCESSING"
    await db.commit()

    raw_bytes = await storage_service.download_bytes(batch.storage_path)

    # Profile headers and column statistics
    t_profile = time.perf_counter()
    try:
        df, profile = profile_erp_file(raw_bytes, batch.original_filename)
    except Exception as e:
        raise UnreadableFile(f"Couldn't read the file: {e}") from e
    profile_s = time.perf_counter() - t_profile
    incoming_cols = [c.column_name for c in profile.columns]
    batch.header_fingerprint = profile.header_fingerprint

    # 1. Exact fingerprint match against an active spec
    active_spec = (
        await db.execute(
            select(MappingSpec)
            .where(
                MappingSpec.client_id == client_id,
                MappingSpec.header_fingerprint == profile.header_fingerprint,
                MappingSpec.is_active.is_(True),
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if active_spec:
        spec_payload = parse_spec_payload(active_spec.spec_payload)

        t_compile = time.perf_counter()
        compilation = compile_and_transform(df, spec_payload)
        # Deterministic pipeline time only (profile + Polars compile): no storage, DB or LLM
        compile_ms = round((profile_s + time.perf_counter() - t_compile) * 1000, 2)
        sem_drift = detect_semantic_drift(
            active_spec.id, active_spec.version, spec_payload, compilation, profile
        )

        if sem_drift:
            spec_id = active_spec.id
            await release_connection(db)
            patched_spec = await draft_drift_patch(spec_payload, profile, sem_drift)
            batch.error = draft_error(df, patched_spec)
            batch.spec_id = spec_id
            batch.status = "DRIFT_QUARANTINED"
            batch.drift_report = sem_drift.model_dump(mode="json")
            batch.draft_spec = patched_spec.model_dump(mode="json")
            batch.rows_total = profile.row_count
            batch.rows_loaded = 0
            batch.execution_ms = elapsed_ms(t0)
            await db.commit()
            return batch.status

        # Happy path: the compiled spec runs with no LLM call
        loaded = await upsert_purchase_orders(db, client_id, batch.id, compilation.valid_rows)
        batch.spec_id = active_spec.id
        batch.status = "COMPLETED"
        batch.rows_total = compilation.rows_total
        batch.rows_loaded = loaded
        batch.dropped_rows = dropped_sample(compilation.invalid_rows)
        batch.execution_ms = elapsed_ms(t0)
        batch.compile_ms = compile_ms
        await db.commit()
        return batch.status

    # 2. No exact match -> structural drift against the client's other active specs
    client_specs = (
        await db.execute(
            select(MappingSpec).where(
                MappingSpec.client_id == client_id, MappingSpec.is_active.is_(True)
            )
        )
    ).scalars().all()
    struct_drift = detect_structural_drift(
        incoming_cols,
        [{"id": s.id, "version": s.version, "source_columns": s.source_columns} for s in client_specs],
    )

    if struct_drift:
        matched = next(s for s in client_specs if s.id == struct_drift.matched_spec_id)
        existing_spec_payload = parse_spec_payload(matched.spec_payload)
        matched_id = matched.id
        await release_connection(db)
        patched_spec = await draft_drift_patch(existing_spec_payload, profile, struct_drift)
        batch.error = draft_error(df, patched_spec)
        batch.spec_id = matched_id
        batch.status = "DRIFT_QUARANTINED"
        batch.drift_report = struct_drift.model_dump(mode="json")
        batch.draft_spec = patched_spec.model_dump(mode="json")
        batch.rows_total = profile.row_count
        batch.rows_loaded = 0
        batch.execution_ms = elapsed_ms(t0)
        await db.commit()
        return batch.status

    # 3. Cold start -> initial v1 draft mapping via the LLM
    await release_connection(db)
    draft_spec = await draft_initial_mapping(profile)
    batch.status = "PENDING_MAPPING"
    batch.error = draft_error(df, draft_spec)
    batch.draft_spec = draft_spec.model_dump(mode="json")
    batch.rows_total = profile.row_count
    batch.rows_loaded = 0
    batch.execution_ms = elapsed_ms(t0)
    await db.commit()
    return batch.status


# ==============================================================================
# 4. Invoices
# ==============================================================================

def norm_upper(value):
    """UPPER(TRIM(x)) for a column or a bound value, matching the expression indexes."""
    return func.upper(func.trim(value))


def norm_lower(value):
    return func.lower(func.trim(value))


def line_item_rows(invoice_id: UUID, items: list[ExtractedLineItem]) -> list[InvoiceLineItem]:
    return [
        InvoiceLineItem(
            invoice_id=invoice_id,
            sku=item.sku,
            description=item.description,
            qty=item.qty,
            unit_price=item.unit_price,
            line_total=item.line_total,
            line_no=idx,
        )
        for idx, item in enumerate(items)
    ]


def po_lock_key(client_id: UUID, po_number: str) -> int:
    """
    A signed 64-bit key for pg_advisory_xact_lock, one per (client, PO). Computed in
    Python so the key is the same on every Postgres version.
    """
    digest = hashlib.sha256(f"{client_id}:{po_number.strip().upper()}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


async def lock_pos(db: AsyncSession, client_id: UUID, po_numbers: list[str | None]) -> None:
    """
    Takes the per-(client, PO) advisory locks until commit, in a fixed order so two
    callers can't deadlock. Two invoices against one PO, checked at the same time,
    would otherwise each miss the other's quantity and could both be approved past
    the ordered amount.
    """
    keys = sorted({po_lock_key(client_id, p) for p in po_numbers if p and p.strip()})
    for key in keys:
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


async def _run_invoice(db: AsyncSession, invoice: Invoice) -> str:
    """Extracts, reconciles and saves an invoice row. Returns the new status."""
    t0 = time.perf_counter()
    client_id = invoice.client_id
    invoice.status = "PROCESSING"
    # A job re-run after a worker died mid-way may find line items from the first try
    await db.execute(delete(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id))
    await db.commit()

    pdf_bytes = await storage_service.download_bytes(invoice.storage_path)

    # 1. Text, vision or OCR-fallback extraction. The slow part, so no lock is held yet.
    await release_connection(db)
    extraction = await extract_invoice_from_pdf(pdf_bytes)
    extracted = extraction.invoice

    # 2. Lock this client's PO for the rest of the transaction
    await lock_pos(db, client_id, [extracted.po_number])

    # 3. Reconciliation context from Postgres
    is_dup = False
    if extracted.invoice_number and extracted.vendor_name:
        dup = await db.execute(
            select(Invoice.id)
            .where(
                Invoice.client_id == client_id,
                Invoice.id != invoice.id,
                norm_lower(Invoice.vendor_name) == norm_lower(extracted.vendor_name),
                norm_lower(Invoice.invoice_number) == norm_lower(extracted.invoice_number),
            )
            .limit(1)
        )
        is_dup = dup.first() is not None

    po_rows: list[CanonicalPORecord] = []
    prior_qty_by_sku: dict[str, Decimal] = {}

    if extracted.po_number:
        po_key = norm_upper(extracted.po_number)
        pos = (
            await db.execute(
                select(CanonicalPurchaseOrder).where(
                    CanonicalPurchaseOrder.client_id == client_id,
                    norm_upper(CanonicalPurchaseOrder.po_number) == po_key,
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

        sku_key = norm_upper(InvoiceLineItem.sku).label("sku_key")
        prior = await db.execute(
            select(sku_key, func.coalesce(func.sum(InvoiceLineItem.qty), 0).label("total_billed"))
            .join(Invoice, Invoice.id == InvoiceLineItem.invoice_id)
            .where(
                Invoice.client_id == client_id,
                norm_upper(Invoice.po_number) == po_key,
                Invoice.status.in_(("AUTO_APPROVED", "APPROVED")),
            )
            .group_by(sku_key)
        )
        for r in prior.mappings().all():
            if r["sku_key"]:
                prior_qty_by_sku[r["sku_key"]] = Decimal(r["total_billed"])

    # 4. Deterministic 2-way reconciliation
    status, discrepancies = reconcile_invoice(
        invoice=extracted,
        po_rows=po_rows,
        previously_billed_qty_by_sku=prior_qty_by_sku,
        is_duplicate_invoice=is_dup,
    )
    if extraction.skipped_pages:
        # Judged on part of the document: never auto-approve
        pages = ", ".join(map(str, extraction.skipped_pages))
        discrepancies.append(Discrepancy(
            code="PAGES_SKIPPED",
            severity="WARNING",
            field_path="pages",
            message=f"Scanned pages {pages} weren't read (limit {MAX_VISION_PAGES} scanned pages); check them against the extraction.",
            actual_value=pages,
        ))
        status = "NEEDS_REVIEW"

    # 5. Save; the commit also releases the PO lock
    invoice.invoice_number = extracted.invoice_number
    invoice.vendor_name = extracted.vendor_name
    invoice.vendor_tax_id = extracted.vendor_tax_id
    invoice.po_number = extracted.po_number
    invoice.invoice_date = extracted.invoice_date
    invoice.currency = extracted.currency
    invoice.subtotal = extracted.subtotal
    invoice.tax_amount = extracted.tax_amount
    invoice.total_amount = extracted.total_amount
    invoice.extraction_confidence = Decimal(str(extracted.extraction_confidence))
    invoice.status = status
    invoice.raw_extraction = extracted.model_dump(mode="json")
    invoice.extraction_mode = extraction.mode
    invoice.discrepancies = [d.model_dump(mode="json") for d in discrepancies]
    invoice.error = None
    db.add_all(line_item_rows(invoice.id, extracted.line_items))
    if status == "AUTO_APPROVED":
        await db.flush()
        await refresh_po_status(db, client_id, [extracted.po_number])
    invoice.processing_ms = elapsed_ms(t0)
    await db.commit()
    return status


# ==============================================================================
# 5. arq jobs
# ==============================================================================

WAITING = ("QUEUED", "PROCESSING")  # PROCESSING: a worker died mid-job and arq re-ran it


async def _process(ctx: dict[str, Any], model: type, row_id: str, run) -> str:
    """Loads the row and runs `run` on it; a failure is recorded on the row as FAILED."""
    pk = UUID(row_id)
    async with AsyncSessionLocal() as db:
        row = await db.get(model, pk)
        if row is None or row.status not in WAITING:
            return "skipped"
        try:
            return await run(db, row)
        except asyncio.CancelledError:
            # arq's job timeout cancels the task; record it, or the row stays PROCESSING
            await asyncio.shield(_mark_failed(db, model, pk, "Cancelled: the job ran past its time limit"))
            raise
        except Exception as e:
            # Failures are recorded on the row, not retried: re-running an LLM call
            # that failed on bad input wastes time
            log.exception("%s %s failed", model.__name__, row_id)
            await _mark_failed(db, model, pk, error_text(e))
            return "FAILED"


async def process_erp_batch(ctx: dict[str, Any], batch_id: str) -> str:
    return await _process(ctx, IngestionBatch, batch_id, _run_erp_batch)


async def process_invoice(ctx: dict[str, Any], invoice_id: str) -> str:
    return await _process(ctx, Invoice, invoice_id, _run_invoice)


async def shutdown(ctx: dict[str, Any]) -> None:
    await engine.dispose()


class WorkerSettings:
    functions = [process_erp_batch, process_invoice]
    redis_settings = redis_settings()
    on_shutdown = shutdown
    max_jobs = settings.WORKER_MAX_JOBS
    # A scanned invoice can take ~30 s per LLM attempt, with retries
    job_timeout = 600
    # arq re-runs a job whose worker died; a job that failed is not retried
    max_tries = 2
    keep_result = 3600
