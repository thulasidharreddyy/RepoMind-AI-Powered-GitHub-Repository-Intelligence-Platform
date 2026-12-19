"""
RepoMind Unit Tests – Phase 11 API Contract, Validation, Error & Health Hardening
==================================================================================
Verifies:
  - Production OpenAPI/Swagger/ReDoc gating vs accurate development OpenAPI contract
  - SSE `text/event-stream` media types and error schemas in OpenAPI output
  - Public `/health` minimization (zero DB banners, raw exceptions, CLI hints, or config leaks)
    plus authenticated `/health/details` and ultra-lightweight `/health/ping`
  - Uniform error envelopes (`detail` + `error_code`), 422 secret-scrubbing (no `input` echo),
    and sanitized 500 JSON responses without breaking ASGI `raise_app_exceptions=True`
  - Path traversal/parameter boundary validation (`404` ownership before `400`/`409`)
  - RateLimitHeaderMiddleware attaching `X-RateLimit-*` onto SSE StreamingResponse frames
"""

import asyncio
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from cryptography.fernet import Fernet
import httpx
import pytest

from app import main
from app.api import deps
from app.api.v1.endpoints import chat as chat_ep
from app.api.v1.endpoints import health as health_ep
from app.core.config import Settings, settings
from app.database import session as database
from app.security.auth import create_access_token
from app.security.rate_limit import reset_rate_limiter

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_rl():
    reset_rate_limiter()
    yield
    reset_rate_limiter()


def _prod_settings(*, expose_docs: bool | None = None) -> Settings:
    pw = secrets.token_hex(20)
    return Settings(
        _env_file=None,
        environment="production",
        debug=False,
        secret_key=secrets.token_hex(32),
        github_token_encryption_key=Fernet.generate_key().decode("ascii"),
        database_url=f"postgresql+asyncpg://repomind:{pw}@db.internal:5432/repomind",
        database_url_sync=f"postgresql+psycopg2://repomind:{pw}@db.internal:5432/repomind",
        expose_api_docs=expose_docs,
    )


async def test_openapi_docs_accuracy_and_production_visibility_gating():
    # 1. Default development app exposes OpenAPI JSON + Swagger + ReDoc accurately
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        docs_r = await client.get("/api/docs")
        redoc_r = await client.get("/api/redoc")
        schema_r = await client.get("/api/openapi.json")
        root_r = await client.get("/")

    assert docs_r.status_code == 200
    assert redoc_r.status_code == 200
    assert schema_r.status_code == 200
    assert root_r.json()["docs"] == "/api/docs"

    spec = schema_r.json()
    paths = spec["paths"]
    for expected_path in (
        "/api/v1/health",
        "/api/v1/health/details",
        "/api/v1/health/ping",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/me",
        "/api/v1/repositories/connect",
        "/api/v1/repositories/{repo_id}/dependency-graph",
        "/api/v1/chat/stream",
        "/api/v1/agents/stream",
        "/api/v1/comparisons/stream",
    ):
        assert expected_path in paths, f"Missing route in OpenAPI: {expected_path}"

    # SSE stream routes document text/event-stream media type & 429 rate-limit response
    for stream_path in (
        "/api/v1/chat/stream",
        "/api/v1/agents/stream",
        "/api/v1/comparisons/stream",
    ):
        post_op = paths[stream_path]["post"]
        assert "text/event-stream" in post_op["responses"]["200"]["content"]
        assert "429" in post_op["responses"]

    # Auth login documents generic 401/403/408/413/422/429
    login_resps = paths["/api/v1/auth/login"]["post"]["responses"]
    for code in ("200", "401", "403", "408", "413", "422", "429"):
        assert code in login_resps

    # 2. Production app hides OpenAPI / Swagger / ReDoc unless EXPOSE_API_DOCS=true
    prod_app = main.create_app(_prod_settings(expose_docs=None))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=prod_app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/docs")).status_code == 404
        assert (await client.get("/api/redoc")).status_code == 404
        assert (await client.get("/api/openapi.json")).status_code == 404
        prod_root = (await client.get("/")).json()
        assert "docs" not in prod_root

    prod_docs_opt_in = main.create_app(_prod_settings(expose_docs=True))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=prod_docs_opt_in), base_url="http://test"
    ) as client:
        assert (await client.get("/api/openapi.json")).status_code == 200
        assert (await client.get("/api/docs")).status_code == 200


async def test_health_redacts_public_operational_details_and_requires_auth_for_details(monkeypatch):
    monkeypatch.setattr(settings, "expose_detailed_health", False)
    monkeypatch.setattr(
        health_ep,
        "check_database_connection",
        AsyncMock(
            return_value={
                "status": "disconnected",
                "error": "FATAL: password authentication failed for host db.secret.internal:5432",
            }
        ),
    )

    class _BoomClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            raise httpx.ConnectError("Connection refused to http://ollama.internal:11434/api/tags")

    monkeypatch.setattr(
        health_ep,
        "httpx",
        SimpleNamespace(AsyncClient=_BoomClient, ConnectError=httpx.ConnectError),
    )

    mock_db = AsyncMock()
    uid = uuid4()
    active_user = SimpleNamespace(id=uid, email="ops@example.com", is_active=True)
    mock_db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: active_user)
    )

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    token = create_access_token(uid)

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Public /health hides DB banner/errors, Ollama URL/errors, env name & config
            r_pub = await client.get("/api/v1/health")
            assert r_pub.status_code == 200
            pub_text = r_pub.text
            assert "db.secret.internal" not in pub_text
            assert "ollama.internal" not in pub_text
            assert "ollama serve" not in pub_text
            pub = r_pub.json()
            assert pub["status"] == "degraded"
            assert pub["environment"] == "restricted"
            assert pub["database"] == {"status": "disconnected", "detail": None}
            assert pub["ollama"] == {"status": "disconnected", "detail": None}
            assert pub["configuration"] == {}

            # 2. /health/details rejects anonymous calls
            r_anon = await client.get("/api/v1/health/details")
            assert r_anon.status_code == 401

            # 3. Authenticated /health/details returns sanitized diagnostics + config, never raw driver exceptions
            monkeypatch.setattr(
                health_ep,
                "check_database_connection",
                AsyncMock(
                    return_value={
                        "status": "connected",
                        "version": "PostgreSQL 16.16 on x86_64-pc-linux-musl, compiled by gcc",
                    }
                ),
            )
            r_det = await client.get(
                "/api/v1/health/details",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_det.status_code == 200
            det = r_det.json()
            assert det["status"] == "ok"
            assert det["environment"] == settings.environment
            assert det["database"]["detail"] == "PostgreSQL 16.16 reachable"
            assert "x86_64-pc-linux-musl" not in r_det.text
            assert "ollama.internal" not in r_det.text
            assert det["ollama"]["detail"] == "Ollama service unreachable"
            assert "llm_model" in det["configuration"]

            # 4. /health/ping stays minimal and lightweight
            r_ping = await client.get("/api/v1/health/ping")
            assert r_ping.status_code == 200
            assert r_ping.json() == {"ping": "pong", "version": settings.app_version}
    finally:
        main.app.dependency_overrides.clear()


async def test_validation_422_never_echoes_secrets_and_error_envelopes_are_consistent(monkeypatch):
    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    uid = uuid4()
    active_user = SimpleNamespace(id=uid, email="val@example.com", is_active=True)
    mock_db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: active_user)
    )
    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    token = create_access_token(uid)

    secret_pw = "TooShort!"
    secret_pat = "ghp_superSecretPAT_DoNotEcho99999"
    bad_refresh = "short"

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Invalid email + short password on /register -> 422 without password/input echo
            r_reg = await client.post(
                "/api/v1/auth/register",
                json={"email": "bad", "password": "x"},
            )
            assert r_reg.status_code == 422
            body_reg = r_reg.json()
            assert body_reg["error_code"] == "validation_error"
            assert isinstance(body_reg["detail"], list)
            for item in body_reg["detail"]:
                assert "input" not in item
                assert set(item.keys()) == {"loc", "msg", "type"}

            # 2. Invalid connect request (blank URL + PAT) -> 422 never echoes PAT
            r_conn = await client.post(
                "/api/v1/repositories/connect",
                json={"url": "   ", "token": secret_pat},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_conn.status_code == 422
            assert secret_pat not in r_conn.text
            assert r_conn.json()["error_code"] == "validation_error"

            # 3. Malformed refresh request -> 422 without echoing submitted string
            r_ref = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": bad_refresh},
            )
            assert r_ref.status_code == 422
            assert all("input" not in e for e in r_ref.json()["detail"])

            # 4. Path traversal on owned repo -> 400; on unowned/missing repo -> 404 first!
            missing_repo_id = uuid4()
            owned_repo_id = uuid4()
            from app.models.user import User

            def _make_execute(*, repo_result=None, raise_on_repo=False):
                async def _exec(stmt):
                    entity = stmt.column_descriptions[0]["entity"] if stmt.column_descriptions else None
                    if entity is User:
                        return SimpleNamespace(scalar_one_or_none=lambda: active_user)
                    if raise_on_repo:
                        raise RuntimeError("sensitive-db-driver-crash")
                    return SimpleNamespace(scalar_one_or_none=lambda: repo_result)

                return AsyncMock(side_effect=_exec)

            mock_db.execute = _make_execute(repo_result=None)
            r_unowned = await client.get(
                f"/api/v1/repositories/{missing_repo_id}/files/%2e%2e/etc/passwd",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_unowned.status_code == 404
            assert r_unowned.json()["error_code"] == "not_found"

            owned_repo = SimpleNamespace(id=owned_repo_id, user_id=uid, full_name="o/r")
            mock_db.execute = _make_execute(repo_result=owned_repo)
            r_trav = await client.get(
                f"/api/v1/repositories/{owned_repo_id}/files/%2e%2e/etc/passwd",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_trav.status_code == 400
            assert r_trav.json()["error_code"] == "bad_request"

            # 5. Unhandled exception -> sanitized JSON 500 without traceback leak
            monkeypatch.setattr(settings, "rate_limit_enabled", False)
            mock_db.execute = _make_execute(raise_on_repo=True)
            r_500 = await client.get(
                "/api/v1/repositories",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_500.status_code == 500
            assert r_500.json() == {
                "detail": "Internal server error.",
                "error_code": "internal_server_error",
            }
            assert "sensitive-db-driver-crash" not in r_500.text
            assert secret_pw not in r_500.text
    finally:
        main.app.dependency_overrides.clear()


async def test_sse_streaming_response_receives_rate_limit_headers(monkeypatch):
    uid = uuid4()
    test_user = SimpleNamespace(id=uid, email="sse-hdr@example.com", is_active=True)
    release_second_chunk = asyncio.Event()

    class _FakeRagService:
        async def prepare_stream(self, **kwargs):
            return SimpleNamespace(close=lambda: None)

        async def iter_sse_events(self, prepared):
            yield "event: metadata\ndata: {}\n\n"
            await release_second_chunk.wait()
            yield "event: done\ndata: {}\n\n"

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_authenticated_write", "10/minute")
    monkeypatch.setitem(main.app.dependency_overrides, deps.get_current_user, lambda: test_user)
    monkeypatch.setitem(main.app.dependency_overrides, chat_ep.get_rag_service, lambda: _FakeRagService())

    async def _override_db():
        yield AsyncMock()

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)

    # Exercise the real full ASGI middleware + FastAPI stack directly to verify true unbuffered delivery
    import json as _json

    payload_bytes = _json.dumps({"repository_id": str(uuid4()), "query": "Explain routing"}).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/chat/stream",
        "raw_path": b"/api/v1/chat/stream",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload_bytes)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 54321),
        "server": ("test", 80),
    }
    sent_body = False

    async def _receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": payload_bytes, "more_body": False}
        await asyncio.sleep(0.05)
        return {"type": "http.request", "body": b"", "more_body": False}

    events: asyncio.Queue = asyncio.Queue()

    async def _send(message):
        await events.put(message)

    app_task = asyncio.create_task(main.app(scope, _receive, _send))
    try:
        start_msg = await asyncio.wait_for(events.get(), timeout=2.0)
        assert start_msg["type"] == "http.response.start"
        assert start_msg["status"] == 200
        resp_hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start_msg["headers"]}
        assert resp_hdrs["content-type"].startswith("text/event-stream")
        assert resp_hdrs["x-ratelimit-limit"] == "10"
        assert resp_hdrs["x-ratelimit-remaining"] == "9"
        assert "x-ratelimit-reset" in resp_hdrs

        # First SSE chunk MUST arrive immediately BEFORE release_second_chunk is set (zero ASGI buffering!)
        first_body = await asyncio.wait_for(events.get(), timeout=2.0)
        assert first_body["type"] == "http.response.body"
        assert b"event: metadata" in first_body["body"]

        # Unblock generator and verify terminal chunk + completion
        release_second_chunk.set()
        collected = first_body["body"]
        while True:
            msg = await asyncio.wait_for(events.get(), timeout=2.0)
            if msg["type"] == "http.response.body":
                collected += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        await asyncio.wait_for(app_task, timeout=2.0)
        assert b"event: done" in collected
    finally:
        release_second_chunk.set()
        if not app_task.done():
            app_task.cancel()
            await asyncio.gather(app_task, return_exceptions=True)
        main.app.dependency_overrides.clear()
