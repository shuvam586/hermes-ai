from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db import get_db
from backend.app.models import Client, IngestionBatch, Invoice
from backend.app.storage import storage_service

router = APIRouter(prefix="/clients", tags=["Clients"])

CLIENT_COLUMNS = ("id", "name", "code", "created_at")


class CreateClientRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@router.get("")
async def list_clients(db: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    res = await db.execute(
        select(*(getattr(Client, c) for c in CLIENT_COLUMNS)).order_by(Client.created_at.desc())
    )
    return [dict(r) for r in res.mappings().all()]


@router.post("", status_code=201)
async def create_client(req: CreateClientRequest, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    client = Client(name=req.name.strip(), code=req.code.strip().upper())
    db.add(client)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail=f"Client code '{client.code}' already exists")
    await db.refresh(client)
    return {c: getattr(client, c) for c in CLIENT_COLUMNS}


@router.delete("/{client_id}")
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
