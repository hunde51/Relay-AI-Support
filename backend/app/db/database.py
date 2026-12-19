from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings
from app.models.base import Base  # noqa: F401 — re-exported for migrations

DATABASE_URL = settings.DATABASE_URL

# hide_parameters: a database error must not put message texts or emails into logs or ai_runs.error.
engine = create_async_engine(DATABASE_URL, echo=False, hide_parameters=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncSession:
    async with SessionLocal() as session:
        yield session
