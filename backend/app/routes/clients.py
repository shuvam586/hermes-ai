from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db import get_db
from backend.app.models import Client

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
