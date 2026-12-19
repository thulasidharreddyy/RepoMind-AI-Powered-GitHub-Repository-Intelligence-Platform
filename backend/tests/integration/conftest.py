"""
RepoMind Integration Test Fixtures (Isolated Test Database)
===========================================================
Ensures all integration tests run strictly against the isolated `repomind_test`
PostgreSQL database (NEVER the `repomind` development database).
Runs Alembic migrations against `repomind_test` before test execution.
"""

import os
import secrets
import subprocess
import sys
import uuid
from dotenv import dotenv_values
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import (
    require_test_database_url,
    settings,
    verify_live_test_database_identity,
)
import app.database.session as db_session_mod
import app.services.repository_service as repo_service_mod
from app.database.session import get_db
from app.main import app
from app.models.user import User
from app.security.auth import create_access_token, hash_password
from app.security.rate_limit import reset_rate_limiter


def _resolve_test_db_urls():
    """
    Resolve and strictly validate isolated test async/sync PostgreSQL URLs,
    comparing against both settings and `.env` development targets so tests can
    never connect to or migrate the development database.
    """
    if not settings.test_database_url:
        # Collection (including pytest -m unit) must work without a database.
        # The session fixture below refuses to connect/migrate without an explicit URL.
        dummy_pw = secrets.token_hex(12)
        return (
            f"postgresql+asyncpg://unit_only:{dummy_pw}@db.invalid/repomind_test",
            f"postgresql+psycopg2://unit_only:{dummy_pw}@db.invalid/repomind_test",
        )

    local_env = dotenv_values(".env")
    app_targets = (
        settings.database_url,
        settings.database_url_sync,
        local_env.get("DATABASE_URL") or "",
        local_env.get("DATABASE_URL_SYNC") or "",
    )
    async_test_url = require_test_database_url(
        settings.test_database_url,
        *app_targets,
        require_connectable_host=True,
        environment=settings.environment,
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
    local_env = dotenv_values(".env")
    verify_live_test_database_identity(
        settings.test_database_url,
        TEST_SYNC_URL,
        settings.database_url,
        settings.database_url_sync,
        local_env.get("DATABASE_URL") or "",
        local_env.get("DATABASE_URL_SYNC") or "",
        require_connectable_host=True,
        environment=settings.environment,
    )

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
    reset_rate_limiter()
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

    reset_rate_limiter()
    app.dependency_overrides.clear()
    await test_engine.dispose()


@pytest_asyncio.fixture
async def db_session():
    """Isolated async session fixture connected to repomind_test."""
    async with TestSessionLocal() as session:
        yield session


async def _create_isolated_test_user(prefix: str) -> User:
    async with TestSessionLocal() as session:
        user = User(
            id=uuid.uuid4(),
            email=f"{prefix}-{uuid.uuid4().hex[:10]}@example.com",
            full_name=f"Integration {prefix}",
            password_hash=hash_password("IntegrationPass123!"),
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _delete_isolated_test_user(user_id: uuid.UUID) -> None:
    async with TestSessionLocal() as session:
        await session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": str(user_id)})
        await session.commit()


@pytest_asyncio.fixture
async def test_user():
    """Create and clean up a real authenticated PostgreSQL User row in repomind_test."""
    user = await _create_isolated_test_user("owner")
    try:
        yield user
    finally:
        await _delete_isolated_test_user(user.id)


@pytest_asyncio.fixture
async def second_user():
    """Create and clean up a second distinct PostgreSQL User row for cross-user isolation checks."""
    user = await _create_isolated_test_user("other")
    try:
        yield user
    finally:
        await _delete_isolated_test_user(user.id)


@pytest_asyncio.fixture
async def anon_client():
    """Unauthenticated HTTP test client bound to FastAPI app with isolated test DB."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def client(test_user):
    """Authenticated HTTP test client bound to FastAPI app with real JWT for `test_user`."""
    token = create_access_token(test_user.id)
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as ac:
        yield ac


@pytest_asyncio.fixture
async def second_user_client(second_user):
    """Authenticated HTTP test client bound to FastAPI app with real JWT for `second_user`."""
    token = create_access_token(second_user.id)
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as ac:
        yield ac
