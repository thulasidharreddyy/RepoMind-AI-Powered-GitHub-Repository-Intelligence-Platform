"""
RepoMind Integration Test Fixtures (Isolated Test Database)
===========================================================
Ensures all integration tests run strictly against the isolated `repomind_test`
PostgreSQL database (NEVER the `repomind` development database).
Runs Alembic migrations against `repomind_test` before test execution.
"""

import os
import subprocess
import sys
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
import app.database.session as db_session_mod
import app.services.repository_service as repo_service_mod
from app.database.session import get_db
from app.main import app


def _resolve_test_db_urls():
    """
    Resolve isolated test async/sync PostgreSQL URLs, asserting they NEVER match
    the development database URL.
    """
    # Collection (including pytest -m unit) must work without a database.
    # The session fixture below refuses to migrate until an explicit URL is supplied.
    async_test_url = settings.test_database_url or "postgresql+asyncpg://unit@db.invalid/repomind_test"

    test_db_name = async_test_url.rpartition("/")[2].split("?")[0]
    if async_test_url == settings.database_url or not test_db_name.endswith("_test"):
        raise RuntimeError(
            "SAFETY ABORT: Integration test database must use a dedicated '_test' database "
            f"(got '{test_db_name}'), never the development DATABASE_URL! "
            "Configure TEST_DATABASE_URL to point to an isolated test database (e.g. repomind_test)."
        )

    sync_test_url = async_test_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    return async_test_url, sync_test_url


TEST_ASYNC_URL, TEST_SYNC_URL = _resolve_test_db_urls()
test_engine = create_async_engine(TEST_ASYNC_URL, pool_pre_ping=True, echo=False)
TestSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


@pytest.fixture(scope="session", autouse=True)
def apply_test_migrations():
    """Ensure the dedicated repomind_test database schema is migrated to Alembic head."""
    if not settings.test_database_url:
        raise pytest.UsageError("Set TEST_DATABASE_URL to a dedicated PostgreSQL test database.")
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = TEST_SYNC_URL
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    alembic_exe = os.path.join(os.path.dirname(sys.executable), "alembic.exe")
    cmd = [alembic_exe if os.path.exists(alembic_exe) else "alembic", "upgrade", "head"]
    result = subprocess.run(cmd, cwd=backend_dir, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"Alembic failed on the isolated test database (exit {result.returncode})."
        )


@pytest_asyncio.fixture(autouse=True)
async def isolate_database_sessions(monkeypatch):
    """
    Redirect FastAPI dependencies and BackgroundTasks AsyncSessionLocal cleanly
    to the isolated test database engine for every integration test.
    """
    async def _override_get_db():
        async with TestSessionLocal() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(db_session_mod, "engine", test_engine)
    monkeypatch.setattr(db_session_mod, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(repo_service_mod, "AsyncSessionLocal", TestSessionLocal)

    yield

    app.dependency_overrides.clear()
    await test_engine.dispose()


@pytest_asyncio.fixture
async def db_session():
    """Isolated async session fixture connected to repomind_test."""
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client():
    """Async HTTP test client bound to FastAPI app with isolated test DB."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
