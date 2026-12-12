"""Alembic environment: synchronous migrations over DIRECT_URL (psycopg)."""
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from backend.app.config import get_settings
from backend.app.db import Base
from backend.app import models  # noqa: F401  (registers tables on Base.metadata)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _sync_url(url: str) -> str:
    """Migrations run synchronously; pin a bare/async URL to the psycopg driver."""
    scheme, sep, rest = url.partition("://")
    if sep and scheme in {"postgres", "postgresql", "postgresql+asyncpg"}:
        return f"postgresql+psycopg://{rest}"
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_sync_url(get_settings().DIRECT_URL),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_sync_url(get_settings().DIRECT_URL), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
