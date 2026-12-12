from typing import Any
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.corrections import HEADER_FIELDS, LINE_FIELDS
from backend.app.db import get_db

router = APIRouter(prefix="/metrics", tags=["Metrics"])


@router.get("/summary")
async def get_metrics_summary(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv_res = await db.execute(
        text("""
            SELECT
                COUNT(*) AS total_invoices,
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
                -- Full request time, including storage upload and DB writes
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