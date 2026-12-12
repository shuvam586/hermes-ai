from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from backend.app.config import get_settings

settings = get_settings()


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
    echo=(settings.ENV == "dev"),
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
