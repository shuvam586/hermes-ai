from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.config import get_settings
from backend.app.db import get_db
from backend.app.llm_client import nim_client
from backend.app.routes import clients, invoices, metrics, onboarding
from backend.app.storage import storage_service

settings = get_settings()
app = FastAPI(title=settings.APP_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(clients.router)
app.include_router(onboarding.router)
app.include_router(invoices.router)
app.include_router(metrics.router)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict:
    db_ok = (await db.execute(text("SELECT 1"))).scalar() == 1
    bucket_ok = await storage_service.bucket_exists()
    models_page = await nim_client.client.models.list()
    available_ids = {m.id for m in models_page.data}

    return {
        "status": "ok" if (db_ok and bucket_ok) else "degraded",
        "postgres": db_ok,
        "storage_bucket": bucket_ok,
        "nim_text_model_available": settings.NIM_TEXT_MODEL in available_ids,
        "nim_vision_model_available": settings.NIM_VISION_MODEL in available_ids,
    }