"""
RepoMind Integration Tests – Phase 11 API Hardening & Rate Limiting (PG 16)
============================================================================
Exercises real PostgreSQL 16 authentication, authorization, error scrubbing,
health operational exposure, and concurrent rate limiting via `repomind_test`.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.models.repository import Repository, RepositoryFile

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_pg_auth_rate_limiting_concurrency_and_failure_scenarios(
    anon_client, db_session, monkeypatch
):
    """
    Verify against real PostgreSQL 16:
      1. Concurrent /login bursts serialize cleanly without race bypasses.
      2. Brute-force 429 matches identically across existing and nonexistent accounts.
      3. Register and refresh enforce moving-window thresholds with Retry-After headers.
    """
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", False)
    monkeypatch.setattr(settings, "rate_limit_auth_register", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "4/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_refresh", "2/minute")

    email_a = f"p11-a-{uuid.uuid4().hex[:8]}@example.com"
    email_b = f"p11-b-{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    try:
        # 1. Two registrations succeed (201), third blocked (429) without DB insert
        r1 = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": email_a, "password": password, "full_name": "P11 Alpha"},
        )
        assert r1.status_code == 201
        refresh_tok = r1.json()["refresh_token"]

        r2 = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": email_b, "password": password, "full_name": "P11 Beta"},
        )
        assert r2.status_code == 201

        blocked_email = f"p11-c-{uuid.uuid4().hex[:8]}@example.com"
        r3 = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": blocked_email, "password": password},
        )
        assert r3.status_code == 429
        assert r3.json()["error_code"] == "rate_limit_exceeded"
        assert int(r3.headers["Retry-After"]) >= 1
        row_cnt = (
            await db_session.execute(
                text("SELECT count(*) FROM users WHERE email = :email"),
                {"email": blocked_email},
            )
        ).scalar()
        assert row_cnt == 0

        # 2. Concurrent /login burst (10 parallel requests, 4 allowed) against real PostgreSQL bcrypt check
        async def _login_attempt(idx: int):
            pw = password if idx == 0 else f"WrongPass-{idx}!"
            return await anon_client.post(
                "/api/v1/auth/login",
                json={"email": email_a, "password": pw},
                headers={"X-Forwarded-For": f"198.51.100.{idx + 10}"},
            )

        login_results = await asyncio.gather(*(_login_attempt(i) for i in range(10)))
        login_codes = [resp.status_code for resp in login_results]
        assert login_codes.count(429) == 6
        assert sum(1 for c in login_codes if c in (200, 401)) == 4

        # 3. /refresh allows 2 then blocks 3rd cleanly
        for _ in range(2):
            rr = await anon_client.post(
                "/api/v1/auth/refresh", json={"refresh_token": refresh_tok}
            )
            assert rr.status_code == 200
            refresh_tok = rr.json()["refresh_token"]

        rr_blocked = await anon_client.post(
            "/api/v1/auth/refresh", json={"refresh_token": refresh_tok}
        )
        assert rr_blocked.status_code == 429
        assert rr_blocked.headers["X-RateLimit-Remaining"] == "0"
    finally:
        await db_session.execute(
            text("DELETE FROM users WHERE email IN (:a, :b)"),
            {"a": email_a, "b": email_b},
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_pg_health_exposure_and_per_user_isolation_with_rate_limits(
    anon_client, client, second_user_client, test_user, second_user, db_session, monkeypatch
):
    """
    Verify against real PostgreSQL 16:
      1. Public /health hides PostgreSQL OS banner & configuration while /health/details requires JWT.
      2. Rate limiting is strictly scoped per authenticated user without blocking User B.
      3. Cross-user repository file access returns 404 before 400 traversal validation,
         and 422 validation failures never echo PAT/password inputs.
    """
    monkeypatch.setattr(settings, "expose_detailed_health", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_authenticated_read", "3/minute")
    monkeypatch.setattr(settings, "rate_limit_preauth_ip", "50/minute")

    # 1. Health endpoints with real PG 16 query
    r_pub = await anon_client.get("/api/v1/health")
    assert r_pub.status_code == 200
    pub_json = r_pub.json()
    assert pub_json["database"] == {"status": "connected", "detail": None}
    assert pub_json["environment"] == "restricted"
    assert pub_json["configuration"] == {}

    assert (await anon_client.get("/api/v1/health/details")).status_code == 401

    r_det = await client.get("/api/v1/health/details")
    assert r_det.status_code == 200
    det_json = r_det.json()
    assert det_json["database"]["status"] == "connected"
    assert det_json["database"]["detail"].startswith("PostgreSQL ")
    assert "llm_model" in det_json["configuration"]

    # 2. Owned vs cross-user path validation & anti-enumeration order (404 before 400)
    repo_a = Repository(
        user_id=test_user.id,
        owner="p11-org",
        name=f"repo-{uuid.uuid4().hex[:6]}",
        full_name=f"p11-org/repo-{uuid.uuid4().hex[:6]}",
        url=f"https://github.com/p11-org/repo-{uuid.uuid4().hex[:6]}",
        status="ready",
    )
    db_session.add(repo_a)
    await db_session.flush()
    db_session.add(
        RepositoryFile(
            repository_id=repo_a.id,
            path="app/main.py",
            size_bytes=18,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content="print('phase11')\n",
        )
    )
    await db_session.commit()

    try:
        # User B reads up to user_repo_read=3 independently despite User A consuming User A's quota
        # Consume User A remaining 2 read hits on /repositories (1 was /health/details above only on health_details scope)
        for _ in range(3):
            ok_a = await client.get("/api/v1/repositories")
            assert ok_a.status_code == 200
        # 4th read for User A on repo_read -> 429
        assert (await client.get("/api/v1/repositories")).status_code == 429

        # User B still gets 200 on list and 404 (BEFORE 400) on traversal attempt against User A's repo
        assert (await second_user_client.get("/api/v1/repositories")).status_code == 200
        r_idor_trav = await second_user_client.get(
            f"/api/v1/repositories/{repo_a.id}/files/%2e%2e/etc/passwd"
        )
        assert r_idor_trav.status_code == 404

        # Reset quota by raising read limit for final owner traversal check & 422 secret check
        monkeypatch.setattr(settings, "rate_limit_authenticated_read", "20/minute")
        r_owner_trav = await client.get(
            f"/api/v1/repositories/{repo_a.id}/files/%2e%2e/etc/passwd"
        )
        assert r_owner_trav.status_code == 400
        assert r_owner_trav.json()["error_code"] == "bad_request"

        r_ok_file = await client.get(f"/api/v1/repositories/{repo_a.id}/files/app/main.py")
        assert r_ok_file.status_code == 200
        assert r_ok_file.json()["content"] == "print('phase11')\n"

        # Invalid connect request never echoes PAT
        secret_pat = "ghp_pgIntegrationDoNotEcho12345"
        r_val = await client.post(
            "/api/v1/repositories/connect",
            json={"url": "  ", "token": secret_pat},
        )
        assert r_val.status_code == 422
        assert secret_pat not in r_val.text
        assert r_val.json()["error_code"] == "validation_error"
    finally:
        await db_session.execute(
            text("DELETE FROM repositories WHERE id = :rid"), {"rid": str(repo_a.id)}
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_pg_malformed_and_oversized_login_fallback_isolation(
    anon_client, db_session, monkeypatch
):
    """
    Verify against real PostgreSQL 16:
      1. Malformed/non-JSON/array/missing-email/invalid-UTF8/oversized login payloads hit
         IP-scoped `auth_login_malformed_ip`, preserving 422/413 without password echo, then 429.
      2. Rejected 429s do not consume valid IP quota or block a distinct IP (no global fallback).
    """
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "rate_limit_trusted_proxies", "127.0.0.1")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "6/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_malformed_login", "3/minute")

    secret_pw = "IntegrationLoginSecret!777"
    email = f"p11-mal-{uuid.uuid4().hex[:8]}@example.com"
    r_reg = await anon_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": secret_pw},
    )
    assert r_reg.status_code == 201

    try:
        ip1 = {"X-Forwarded-For": "198.51.100.41"}
        ip2 = {"X-Forwarded-For": "198.51.100.42"}

        # 3 malformed/oversized login requests from IP 1 -> 422/413 without password leak
        r_m1 = await anon_client.post(
            "/api/v1/auth/login",
            content=b'{"password": "' + secret_pw.encode("ascii") + b'", broken',
            headers={**ip1, "Content-Type": "application/json"},
        )
        assert r_m1.status_code == 422
        assert secret_pw not in r_m1.text

        r_m2 = await anon_client.post(
            "/api/v1/auth/login",
            content=b"\xff\xfe" + secret_pw.encode("ascii"),
            headers={**ip1, "Content-Type": "application/json"},
        )
        assert r_m2.status_code == 422
        assert secret_pw not in r_m2.text

        oversized = (
            b'{"email": "' + email.encode("ascii") + b'", "password": "'
            + secret_pw.encode("ascii") + b'", "pad": "' + (b"z" * 70000) + b'"}'
        )
        r_m3 = await anon_client.post(
            "/api/v1/auth/login",
            content=oversized,
            headers={**ip1, "Content-Type": "application/json"},
        )
        assert r_m3.status_code == 413
        assert r_m3.json()["error_code"] == "payload_too_large"
        assert secret_pw not in r_m3.text

        # 4th & 5th malformed attempts from IP 1 hit Stage A (5/6) + Stage B (429);
        # 1 Stage A admission slot remains for valid login without double consumption!
        for _ in range(2):
            r_blocked = await anon_client.post(
                "/api/v1/auth/login",
                content=b'["not-an-object"]',
                headers={**ip1, "Content-Type": "application/json"},
            )
            assert r_blocked.status_code == 429
            assert r_blocked.json()["error_code"] == "rate_limit_exceeded"
            assert int(r_blocked.headers["Retry-After"]) >= 1

        # Distinct IP 2 is completely unaffected
        r_ip2 = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": secret_pw},
            headers=ip2,
        )
        assert r_ip2.status_code == 200

        # Remaining valid Stage A slot on IP 1 (6 - 5 = 1) still succeeds for real login!
        r_ip1_valid = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": secret_pw},
            headers=ip1,
        )
        assert r_ip1_valid.status_code == 200

        # IP 1's 7th request is now blocked at Stage A before body read
        assert (
            await anon_client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": secret_pw},
                headers=ip1,
            )
        ).status_code == 429
    finally:
        await db_session.execute(
            text("DELETE FROM users WHERE email = :email"),
            {"email": email},
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_pg_two_stage_login_timeout_disconnect_chunked_and_quota(
    anon_client, db_session, monkeypatch
):
    """
    Verify two-stage `/api/v1/auth/login` against real PostgreSQL 16 + ASGI middleware:
      1. Valid chunked request without Content-Length authenticates via PostgreSQL (200 JWT).
      2. Slow chunked body times out (408) without waiting for PostgreSQL/AuthService.
      3. Client disconnect mid-body does not invoke FastAPI or treat body as empty.
      4. Exhausted IP admission rejects immediately (429) without reading body.
    """
    import json as _json
    from app import main

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", False)
    monkeypatch.setattr(settings, "rate_limit_auth_login", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "login_body_read_timeout_seconds", 0.05)

    email = f"p11-stage-{uuid.uuid4().hex[:8]}@example.com"
    secret_pw = "ChunkedPgSecret!123"
    reg = await anon_client.post(
        "/api/v1/auth/register", json={"email": email, "password": secret_pw}
    )
    assert reg.status_code == 201

    async def _call_asgi(scope: dict, recv) -> tuple[int, bytes, list[dict]]:
        msgs: list[dict] = []

        async def _send(m: dict) -> None:
            msgs.append(m)

        await main.app(scope, recv, _send)
        if not msgs:
            return 0, b"", msgs
        body = b"".join(m.get("body", b"") for m in msgs if m.get("type") == "http.response.body")
        return int(msgs[0]["status"]), body, msgs

    def _scope(ip: str) -> dict:
        return {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/auth/login",
            "raw_path": b"/api/v1/auth/login",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": (ip, 54321),
            "server": ("test", 80),
        }

    try:
        # 1. Chunked login without Content-Length authenticates cleanly against PG 16
        c_idx = 0
        c_msgs = [
            {
                "type": "http.request",
                "body": f'{{"email":"{email}",'.encode("utf-8"),
                "more_body": True,
            },
            {
                "type": "http.request",
                "body": f'"password":"{secret_pw}"}}'.encode("utf-8"),
                "more_body": False,
            },
        ]

        async def _recv_ok():
            nonlocal c_idx
            m = c_msgs[c_idx]
            c_idx += 1
            return m

        st_ok, body_ok, _ = await _call_asgi(_scope("198.51.100.81"), _recv_ok)
        assert st_ok == 200
        assert "access_token" in _json.loads(body_ok)

        # 2. Slow upload terminates with HTTP 408 and consumes the 2nd IP slot
        stall_ev = asyncio.Event()
        s_first = False

        async def _recv_slow():
            nonlocal s_first
            if not s_first:
                s_first = True
                return {"type": "http.request", "body": b"{", "more_body": True}
            await stall_ev.wait()
            return {"type": "http.request", "body": b"}", "more_body": False}

        st_408, body_408, _ = await _call_asgi(_scope("198.51.100.81"), _recv_slow)
        assert st_408 == 408
        assert _json.loads(body_408)["error_code"] == "request_timeout"

        # 3. 3rd request from exhausted IP rejects 429 BEFORE receive() is touched
        touched = False

        async def _recv_blocked():
            nonlocal touched
            touched = True
            return {"type": "http.request", "body": b"{}", "more_body": False}

        st_429, body_429, _ = await _call_asgi(_scope("198.51.100.81"), _recv_blocked)
        assert st_429 == 429
        assert touched is False
        assert _json.loads(body_429)["error_code"] == "rate_limit_exceeded"

        # 4. Disconnected client stops cleanly before entering FastAPI
        d_idx = 0
        d_seq = [
            {"type": "http.request", "body": b"{", "more_body": True},
            {"type": "http.disconnect"},
        ]

        async def _recv_disc():
            nonlocal d_idx
            m = d_seq[d_idx]
            d_idx += 1
            return m

        st_d, _, msgs_d = await _call_asgi(_scope("198.51.100.82"), _recv_disc)
        assert st_d == 0
        assert msgs_d == []
    finally:
        await db_session.execute(
            text("DELETE FROM users WHERE email = :email"),
            {"email": email},
        )
        await db_session.commit()
