"""
RepoMind Database Initialization
=================================
Fallback helper to create SQLAlchemy tables. Note: Alembic migrations
(`alembic upgrade head`) are the authoritative schema migration mechanism.
"""

from app.database.session import engine, Base
from app.models import (  # noqa: F401
    CodeUnit,
    Conversation,
    Message,
    Repository,
    RepositoryFile,
    SourceReference,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


async def init_db() -> None:
    """Create all registered database tables."""
    async with engine.begin() as conn:
        logger.info("creating_database_tables")
        await conn.run_sync(Base.metadata.create_all)
        logger.info("database_tables_created_successfully")


if __name__ == "__main__":
    import asyncio
    asyncio.run(init_db())
