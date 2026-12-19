"""
Alembic Environment Configuration
====================================
This file is called by Alembic when running migrations.

What it does:
  - Loads our SQLAlchemy models so Alembic can detect schema changes
  - Reads the database URL from our Settings (not hardcoded)
  - Runs migrations in either "online" (live DB) or "offline" (SQL script) mode

Why do we need this?
  Alembic needs to know:
    1. What tables/columns exist in our code (via SQLAlchemy models)
    2. What tables/columns exist in the actual database
  It compares the two and generates migration scripts for the differences.
"""

from logging.config import fileConfig
from sqlalchemy import engine_from_config, pool
from alembic import context
import sys
import os

# Make sure the app package is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Load our application settings and models
from app.core.config import settings
from app.database.session import Base
from app.models import (  # noqa: F401
    AgentRun,
    AgentSourceReference,
    AgentStepLog,
    CodeUnit,
    Comparison,
    ComparisonSourceReference,
    Conversation,
    Message,
    Repository,
    RepositoryFile,
    SourceReference,
    User,
)

# Alembic Config object (gives access to alembic.ini values)
config = context.config

# Override sqlalchemy.url with explicit env var (for test DBs) or settings value
sync_url = os.environ.get("ALEMBIC_DATABASE_URL") or os.environ.get("DATABASE_URL_SYNC") or settings.database_url_sync
config.set_main_option("sqlalchemy.url", sync_url)

# Configure Python logging from alembic.ini
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Point Alembic at our SQLAlchemy metadata
# This is how Alembic knows what tables our app defines
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """
    Offline mode: generate SQL scripts without connecting to the database.
    Useful for reviewing what will change before applying.
    Usage: alembic upgrade head --sql > migration.sql
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """
    Online mode: connect to the database and apply migrations directly.
    This is what runs when you do: alembic upgrade head
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,  # Don't pool connections during migrations
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
