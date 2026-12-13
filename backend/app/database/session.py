"""
RepoMind Backend – Database Engine & Session Management
========================================================
Manages the async PostgreSQL connection using SQLAlchemy 2.x.

Key concepts:
  - engine: The connection pool to PostgreSQL. Created once at startup.
  - AsyncSession: A single database "conversation". Created per HTTP request.
  - get_db(): A FastAPI dependency that provides a session and auto-closes it.

Why async?
  FastAPI is async-first. Using async database sessions means the server
  can handle other requests while waiting for a database query to complete,
  instead of blocking an entire thread.
"""

from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import text
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# ---- Engine ----
# pool_pre_ping=True: Test the connection before each use.
# This prevents "connection closed" errors after PostgreSQL restarts.
# pool_size=5: Keep 5 connections open (conservative for 16 GB RAM).
# max_overflow=10: Allow up to 10 extra connections under load.
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    echo=settings.debug,  # Log SQL queries in development
)

# ---- Session Factory ----
# AsyncSessionLocal creates new session objects.
# expire_on_commit=False: Allows accessing attributes after commit
# without an extra database round-trip.
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


# ---- Base Model ----
class Base(DeclarativeBase):
    """
    All SQLAlchemy ORM models inherit from this Base.
    Keeps all models in one metadata registry for Alembic to discover.
    """
    pass


# ---- FastAPI Dependency ----
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that provides an async database session.

    Usage in a route:
        @router.get("/example")
        async def example(db: AsyncSession = Depends(get_db)):
            result = await db.execute(select(User))

    The 'async with' ensures the session is always closed, even on errors.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---- Health Check ----
async def check_database_connection() -> dict:
    """
    Test the database connection. Used by the /health endpoint.
    Returns a dict with status and version info.
    """
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(text("SELECT version()"))
            version = result.scalar()
            return {
                "status": "connected",
                "version": version,
            }
    except Exception as e:
        logger.error("database_connection_failed", error=str(e))
        return {
            "status": "disconnected",
            "error": str(e),
        }
