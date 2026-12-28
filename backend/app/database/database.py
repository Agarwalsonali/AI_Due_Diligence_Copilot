import ssl
from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings

database_url = settings.DATABASE_URL
if database_url.startswith("postgres://"):
    database_url = "postgresql+asyncpg://" + database_url[len("postgres://"):]
elif database_url.startswith("postgresql://"):
    database_url = "postgresql+asyncpg://" + database_url[len("postgresql://"):]

url = make_url(database_url)
query = dict(url.query)
ssl_mode = query.pop("sslmode", None)
# asyncpg enforces certificate verification through its SSL context; this
# libpq-only URL option is removed so Neon URIs work with the asyncpg driver.
query.pop("channel_binding", None)
database_url = url.set(query=query)
connect_args = (
    {"ssl": ssl.create_default_context()}
    if settings.DATABASE_SSL or ssl_mode in {"require", "verify-ca", "verify-full"}
    else {}
)

engine = create_async_engine(
    database_url,
    connect_args=connect_args,
    pool_size=settings.DATABASE_POOL_SIZE,
    max_overflow=settings.DATABASE_MAX_OVERFLOW,
    pool_timeout=30,
    pool_pre_ping=True,
    echo=False,
)

async_session_maker = async_sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)

class Base(DeclarativeBase):
    pass

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        yield session

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Lightweight column migration: create_all does not add new columns to
        # tables that already exist. reports.file_data stores the generated PDF
        # bytes in the database (added 2026-10).
        if engine.dialect.name == "postgresql":
            from sqlalchemy import text
            await conn.execute(text(
                "ALTER TABLE reports ADD COLUMN IF NOT EXISTS file_data BYTEA"
            ))
