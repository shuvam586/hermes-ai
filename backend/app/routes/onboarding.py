import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.compiler import compile_and_transform
from backend.app.db import get_db, release_connection
from backend.app.drift_detector import detect_semantic_drift, detect_structural_drift
from backend.app.mapper_llm import draft_drift_patch, draft_initial_mapping
from backend.app.models import CanonicalPurchaseOrder, IngestionBatch, MappingSpec
from backend.app.po_status import refresh_po_status
from backend.app.profiler import profile_erp_file
from backend.app.schemas import MappingSpecPayload
from backend.app.storage import storage_service

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])

BATCH_LIST_COLUMNS = (
    "id", "client_id", "spec_id", "original_filename", "header_fingerprint", "status",
    "drift_report", "draft_spec", "rows_total", "rows_loaded", "execution_ms", "compile_ms", "created_at",
)


class PreviewRequest(BaseModel):
    batch_id: UUID
    spec_payload: MappingSpecPayload


class ApproveSpecRequest(BaseModel):
    batch_id: UUID
    spec_payload: MappingSpecPayload


def _parse_spec_payload(raw_payload: Any) -> MappingSpecPayload:
    if isinstance(raw_payload, str):
        return MappingSpecPayload.model_validate_json(raw_payload)
    return MappingSpecPayload.model_validate(raw_payload)


def _elapsed_ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


async def _upsert_purchase_orders(
    db: AsyncSession,
    client_id: UUID,
    batch_id: UUID,
    rows: list[dict[str, Any]],
) -> int:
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
        for r in rows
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
    return len(values)


def _quarantine_response(batch_id, profile, drift, existing_spec, patched_spec, preview) -> dict[str, Any]:
    return {
        "batch_id": str(batch_id),
        "status": "DRIFT_QUARANTINED",
        "profile": profile.model_dump(mode="json"),
        "drift_report": drift.model_dump(mode="json"),
        "existing_spec": existing_spec.model_dump(mode="json"),
        "draft_spec": patched_spec.model_dump(mode="json"),
        "preview_rows": preview.valid_rows,
        "coercion_warnings": preview.coercion_warnings,
    }


@router.post("/upload")
async def upload_erp_batch(
    client_id: UUID = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    t0 = time.perf_counter()
    raw_bytes = await file.read()
    filename = file.filename or "upload.csv"
    batch_id = uuid4()
    storage_path = f"erp-batches/{client_id}/{batch_id}_{filename}"

    # 1. Persist raw file in Supabase Storage for deterministic replay
    await storage_service.upload_bytes(
        path=storage_path,
        data=raw_bytes,
        content_type=file.content_type or "application/octet-stream",
    )

    # 2. Profile headers and column statistics
    t_profile = time.perf_counter()
    df, profile = profile_erp_file(raw_bytes, filename)
    profile_s = time.perf_counter() - t_profile
    incoming_cols = [c.column_name for c in profile.columns]

    def new_batch(**fields: Any) -> IngestionBatch:
        return IngestionBatch(
            id=batch_id,
            client_id=client_id,
            storage_path=storage_path,
            original_filename=filename,
            header_fingerprint=profile.header_fingerprint,
            **fields,
        )

    # 3. Exact fingerprint match against an active spec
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
        spec_payload = _parse_spec_payload(active_spec.spec_payload)

        t_compile = time.perf_counter()
        compilation = compile_and_transform(df, spec_payload)
        # Deterministic pipeline time only (profile + Polars compile): no storage, DB or LLM
        compile_ms = round((profile_s + time.perf_counter() - t_compile) * 1000, 2)
        sem_drift = detect_semantic_drift(
            active_spec.id, active_spec.version, spec_payload, compilation, profile
        )

        if sem_drift:
            await release_connection(db)
            patched_spec = await draft_drift_patch(spec_payload, profile, sem_drift)
            preview = compile_and_transform(df, patched_spec, limit=20)
            db.add(new_batch(
                spec_id=active_spec.id,
                status="DRIFT_QUARANTINED",
                drift_report=sem_drift.model_dump(mode="json"),
                draft_spec=patched_spec.model_dump(mode="json"),
                rows_total=profile.row_count,
                rows_loaded=0,
                execution_ms=_elapsed_ms(t0),
            ))
            await db.commit()
            return _quarantine_response(batch_id, profile, sem_drift, spec_payload, patched_spec, preview)

        # Happy path: flush the parent batch row first so the PO foreign key holds
        elapsed_ms = _elapsed_ms(t0)
        db.add(new_batch(
            spec_id=active_spec.id,
            status="COMPLETED",
            rows_total=compilation.rows_total,
            rows_loaded=len(compilation.valid_rows),
            execution_ms=elapsed_ms,
            compile_ms=compile_ms,
        ))
        await db.flush()
        loaded = await _upsert_purchase_orders(db, client_id, batch_id, compilation.valid_rows)
        await db.commit()
        return {
            "batch_id": str(batch_id),
            "status": "COMPLETED",
            "spec_id": str(active_spec.id),
            "spec_version": active_spec.version,
            "rows_total": compilation.rows_total,
            "rows_loaded": loaded,
            "execution_ms": elapsed_ms,
            "compile_ms": compile_ms,
        }

    # 4. No exact match -> structural drift against the client's other active specs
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
        existing_spec_payload = _parse_spec_payload(matched.spec_payload)
        await release_connection(db)
        patched_spec = await draft_drift_patch(existing_spec_payload, profile, struct_drift)
        preview = compile_and_transform(df, patched_spec, limit=20)
        db.add(new_batch(
            spec_id=matched.id,
            status="DRIFT_QUARANTINED",
            drift_report=struct_drift.model_dump(mode="json"),
            draft_spec=patched_spec.model_dump(mode="json"),
            rows_total=profile.row_count,
            rows_loaded=0,
            execution_ms=_elapsed_ms(t0),
        ))
        await db.commit()
        return _quarantine_response(batch_id, profile, struct_drift, existing_spec_payload, patched_spec, preview)

    # 5. Cold start -> initial v1 draft mapping via the LLM
    await release_connection(db)
    draft_spec = await draft_initial_mapping(profile)
    preview = compile_and_transform(df, draft_spec, limit=20)
    db.add(new_batch(
        status="PENDING_MAPPING",
        draft_spec=draft_spec.model_dump(mode="json"),
        rows_total=profile.row_count,
        rows_loaded=0,
        execution_ms=_elapsed_ms(t0),
    ))
    await db.commit()

    return {
        "batch_id": str(batch_id),
        "status": "PENDING_MAPPING",
        "profile": profile.model_dump(mode="json"),
        "draft_spec": draft_spec.model_dump(mode="json"),
        "preview_rows": preview.valid_rows,
        "coercion_warnings": preview.coercion_warnings,
        "field_null_rates": preview.field_null_rates,
    }


@router.post("/specs/preview")
async def preview_spec(
    req: PreviewRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    batch = await db.get(IngestionBatch, req.batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    await release_connection(db)
    raw_bytes = await storage_service.download_bytes(batch.storage_path)
    df, profile = profile_erp_file(raw_bytes, batch.original_filename)
    preview = compile_and_transform(df, req.spec_payload, limit=20)

    return {
        "profile": profile.model_dump(mode="json"),
        "preview_rows": preview.valid_rows,
        "coercion_warnings": preview.coercion_warnings,
        "invalid_sample_count": len(preview.invalid_rows),
        # Rows a required field turned null in; the studio shows them so the
        # operator sees what the spec would drop
        "invalid_rows": preview.invalid_rows,
        "field_null_rates": preview.field_null_rates,
    }


@router.post("/specs/approve")
async def approve_spec_and_execute(
    req: ApproveSpecRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    t0 = time.perf_counter()
    batch = await db.get(IngestionBatch, req.batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    client_id = batch.client_id
    fp = batch.header_fingerprint

    # Replay the stored raw file from Supabase Storage
    await release_connection(db)
    raw_bytes = await storage_service.download_bytes(batch.storage_path)
    t_profile = time.perf_counter()
    df, profile = profile_erp_file(raw_bytes, batch.original_filename)
    profile_s = time.perf_counter() - t_profile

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
    await db.flush()

    # Execute the compiled spec deterministically
    t_compile = time.perf_counter()
    compilation = compile_and_transform(df, req.spec_payload)
    compile_ms = round((profile_s + time.perf_counter() - t_compile) * 1000, 2)
    loaded = await _upsert_purchase_orders(db, client_id, batch.id, compilation.valid_rows)
    elapsed_ms = _elapsed_ms(t0)

    batch.spec_id = new_spec.id
    batch.status = "COMPLETED"
    batch.rows_total = compilation.rows_total
    batch.rows_loaded = loaded
    batch.execution_ms = elapsed_ms
    batch.compile_ms = compile_ms
    await db.commit()

    return {
        "batch_id": str(batch.id),
        "spec_id": str(new_spec.id),
        "version": next_version,
        "status": "COMPLETED",
        "rows_total": compilation.rows_total,
        "rows_loaded": loaded,
        "execution_ms": elapsed_ms,
        "compile_ms": compile_ms,
    }


@router.get("/batches")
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


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: UUID, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """One batch plus, for a drifted batch, the spec it drifted from (the diff's left side)."""
    batch = await db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    data = {c: getattr(batch, c) for c in BATCH_LIST_COLUMNS}
    existing = await db.get(MappingSpec, batch.spec_id) if batch.spec_id else None
    data["existing_spec"] = existing.spec_payload if existing else None
    data["existing_spec_version"] = existing.version if existing else None
    return data
