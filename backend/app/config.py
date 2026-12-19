"""Settings from .env, the async Postgres session, and Supabase Storage."""
import asyncio
from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from supabase import Client, create_client


# ==============================================================================
# Settings
# ==============================================================================

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    APP_NAME: str = "Hermes AI"
    SQL_ECHO: bool = False  # log every SQL statement with its values; off by default
    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    MAX_UPLOAD_MB: int = 25

    # Supabase Postgres
    DATABASE_URL: str

    # Supabase Storage
    SUPABASE_URL: str
    SUPABASE_SERVICE_ROLE_KEY: str
    SUPABASE_BUCKET: str = "hermes-docs"

    # LLM provider. Both are reached through their OpenAI-compatible endpoints;
    # only the chosen provider's key is required.
    LLM_PROVIDER: Literal["nim", "gemini"] = "gemini"

    # NVIDIA NIM
    NVIDIA_API_KEY: str | None = None
    NVIDIA_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NIM_TEXT_MODEL: str = "nvidia/nemotron-3.5-bolt-e4b"
    NIM_VISION_MODEL: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"

    # Google Gemini
    GEMINI_API_KEY: str | None = None
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    GEMINI_TEXT_MODEL: str = "gemini-3.1-flash-lite"
    GEMINI_VISION_MODEL: str = "gemini-3.1-flash-lite"

    LLM_TIMEOUT_SECONDS: float = 90.0
    # SDK retries per call (it waits as long as a 429 asks). Unset: 6 for Gemini,
    # whose free tier rate-limits bursts, 2 for NIM.
    LLM_MAX_RETRIES: int | None = None
    # When the vision model is unavailable (5xx, 429, timeout, connection error),
    # read scanned pages with local OCR and send the text to the text model.
    OCR_FALLBACK: bool = True

    # Background processing: uploads are queued on Redis and processed by
    # `arq backend.app.worker.WorkerSettings`.
    # 127.0.0.1, not localhost: on Windows localhost tries IPv6 first, and arq's
    # 1 s connect timeout expires before the IPv4 fallback
    REDIS_URL: str = "redis://127.0.0.1:6379"
    WORKER_MAX_JOBS: int = 4

    @model_validator(mode="after")
    def _provider_key_present(self) -> "Settings":
        key = self.GEMINI_API_KEY if self.LLM_PROVIDER == "gemini" else self.NVIDIA_API_KEY
        if not key:
            name = "GEMINI_API_KEY" if self.LLM_PROVIDER == "gemini" else "NVIDIA_API_KEY"
            raise ValueError(f"LLM_PROVIDER={self.LLM_PROVIDER} needs {name}")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()


# ==============================================================================
# Database
# ==============================================================================

def async_database_url(url: str) -> str:
    """
    Pins the async engine to asyncpg. A bare `postgresql://` URL makes SQLAlchemy
    2.1 pick psycopg, whose async mode cannot run on Windows' default event loop.
    """
    scheme, sep, rest = url.partition("://")
    if sep and scheme in {"postgres", "postgresql", "postgresql+psycopg", "postgresql+psycopg2"}:
        return f"postgresql+asyncpg://{rest}"
    return url


engine = create_async_engine(
    async_database_url(settings.DATABASE_URL),
    echo=settings.SQL_ECHO,
    pool_pre_ping=True,
    # Idle connections to the Supabase pooler were silently dropped somewhere
    # between 5 and 7 minutes (measured), and a pre-ping on a dead socket takes
    # ~25 s to fail. Replace pooled connections before they get that old.
    pool_recycle=240,
    pool_size=5,
    max_overflow=10,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def release_connection(db: AsyncSession) -> None:
    """
    Ends the session's read-only transaction so its connection goes back to the
    pool. Call before a slow external call (Storage, LLM): holding a connection
    through one let it outlive the pooler's idle cutoff and die mid-request.
    With expire_on_commit=False, loaded objects stay usable; the next query
    checks out a fresh, pre-pinged connection.
    """
    await db.commit()


# ==============================================================================
# Supabase Storage
# ==============================================================================

class StorageService:
    def __init__(self) -> None:
        self._client: Client = create_client(
            settings.SUPABASE_URL,
            settings.SUPABASE_SERVICE_ROLE_KEY,
        )
        self.bucket = settings.SUPABASE_BUCKET

    async def upload_bytes(
        self,
        path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        upsert: bool = True,
    ) -> str:
        def _upload() -> None:
            self._client.storage.from_(self.bucket).upload(
                path=path,
                file=data,
                file_options={
                    "content-type": content_type,
                    "upsert": str(upsert).lower(),
                },
            )

        await asyncio.to_thread(_upload)
        return path

    async def download_bytes(self, path: str) -> bytes:
        def _download() -> bytes:
            return self._client.storage.from_(self.bucket).download(path)

        return await asyncio.to_thread(_download)

    async def remove_files(self, paths: list[str]) -> int:
        if not paths:
            return 0

        def _remove() -> list[dict]:
            return self._client.storage.from_(self.bucket).remove(paths)

        removed = await asyncio.to_thread(_remove)
        return len(removed)

    async def get_signed_url(self, path: str, expires_in: int = 3600) -> str:
        def _sign() -> str:
            res = self._client.storage.from_(self.bucket).create_signed_url(
                path=path,
                expires_in=expires_in,
            )
            return res["signedURL"]

        return await asyncio.to_thread(_sign)

    async def bucket_exists(self) -> bool:
        def _check() -> bool:
            buckets = self._client.storage.list_buckets()
            return any(b.name == self.bucket for b in buckets)

        return await asyncio.to_thread(_check)


storage_service = StorageService()
