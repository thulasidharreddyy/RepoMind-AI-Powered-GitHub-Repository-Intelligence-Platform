"""
RepoMind Unit Tests – Phase 11 Authentication & API Rate Limiting
==================================================================
Verifies:
  - Trusted-proxy IP extraction and X-Forwarded-For spoofing resistance
  - Settings validators for rate-limit rules and trusted proxy CIDRs
  - Auth endpoint rate limits (/register, /login per-IP & per-email, /refresh, /me)
  - Concurrency-safe enforcement under simultaneous async bursts (`asyncio.gather`)
  - Generic non-enumerating 429 payloads with Retry-After and X-RateLimit-* headers
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from starlette.requests import Request

from app import main
from app.core.config import Settings, settings
from app.database import session as database
from app.security.auth import create_access_token, hash_password
from app.security.rate_limit import (
    _STORAGE,
    _hash_identifier,
    _inspect_login_rate_identity,
    enforce_login_rate_limit_bytes,
    get_client_ip,
    reset_rate_limiter,
)
from app.services.auth_service import AuthService, InvalidCredentialsError

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_rate_limits():
    reset_rate_limiter()
    yield
    reset_rate_limiter()


def _make_request(*, peer_host: str = "127.0.0.1", headers: dict | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": raw_headers,
        "client": (peer_host, 54321),
    }
    return Request(scope)


def test_rate_limit_config_validators():
    from cryptography.fernet import Fernet

    valid_fernet = Fernet.generate_key().decode("utf-8")
    base = dict(
        _env_file=None,
        secret_key="x" * 64,
        github_token_encryption_key=valid_fernet,
        database_url="postgresql+asyncpg://u:p@localhost:5432/repomind",
        database_url_sync="postgresql+psycopg2://u:p@localhost:5432/repomind",
    )

    s_ok = Settings(
        **base,
        rate_limit_auth_login="5/minute",
        rate_limit_auth_login_account="20/5 minutes",
        rate_limit_auth_malformed_login="5/minute",
        login_body_read_timeout_seconds=0.5,
        rate_limit_trusted_proxies="127.0.0.1,10.0.0.0/8",
    )
    assert s_ok.rate_limit_auth_login == "5/minute"
    assert s_ok.rate_limit_auth_malformed_login == "5/minute"
    assert s_ok.login_body_read_timeout_seconds == 0.5
    assert s_ok.rate_limit_trusted_proxies == "127.0.0.1,10.0.0.0/8"

    for bad_rule in ("invalid-rule", "0/minute", ""):
        with pytest.raises(ValueError):
            Settings(**base, rate_limit_auth_login=bad_rule)

    for bad_timeout in (0.0, -1.0, 121.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            Settings(**base, login_body_read_timeout_seconds=bad_timeout)

    with pytest.raises(ValueError):
        Settings(**base, rate_limit_trusted_proxies="127.0.0.1,not-a-cidr")


def test_client_ip_resolution_blocks_spoofing_and_honors_trusted_proxies(monkeypatch):
    # 1. Default trust_proxy_headers=False ignores spoofed X-Forwarded-For / X-Real-IP completely
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", False)
    req_spoof = _make_request(
        peer_host="198.51.100.25",
        headers={"X-Forwarded-For": "203.0.113.99", "X-Real-IP": "203.0.113.88"},
    )
    assert get_client_ip(req_spoof) == "198.51.100.25"

    # 2. When trust enabled, untrusted direct peers STILL cannot spoof X-Forwarded-For
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "rate_limit_trusted_proxies", "127.0.0.1,172.18.0.0/16")
    assert get_client_ip(req_spoof) == "198.51.100.25"

    # 3. Trusted proxy chain walks right-to-left skipping trusted proxies cleanly
    req_proxied = _make_request(
        peer_host="172.18.0.5",
        headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.42, 172.18.0.2"},
    )
    assert get_client_ip(req_proxied) == "198.51.100.42"

    # 4. Malformed X-Forwarded-For stops on corrupt hop without trusting leftward spoofs, falling back to X-Real-IP/peer
    req_bad = _make_request(
        peer_host="127.0.0.1",
        headers={"X-Forwarded-For": "not-an-ip, bad", "X-Real-IP": "198.51.100.77"},
    )
    assert get_client_ip(req_bad) == "198.51.100.77"

    req_corrupt_mid = _make_request(
        peer_host="172.18.0.5",
        headers={"X-Forwarded-For": "1.2.3.4, corrupt-hop, 172.18.0.2"},
    )
    assert get_client_ip(req_corrupt_mid) == "172.18.0.5"

    # 5. Canonical IPv6 normalization prevents formatting bypasses
    req_v6_a = _make_request(peer_host="2001:0db8:0000:0000::1")
    req_v6_b = _make_request(peer_host="2001:db8::1")
    assert get_client_ip(req_v6_a) == get_client_ip(req_v6_b) == "2001:db8::1"


async def test_auth_register_login_refresh_rate_limits_and_headers(monkeypatch):
    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", False)
    monkeypatch.setattr(settings, "rate_limit_auth_register", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "3/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_refresh", "2/minute")

    uid = uuid4()
    user_ns = SimpleNamespace(
        id=uid,
        email="alice@example.com",
        full_name="Alice",
        is_active=True,
        created_at="2026-12-17T00:00:00Z",
    )
    token_payload = {
        "access_token": create_access_token(uid),
        "refresh_token": "r" * 40,
        "token_type": "bearer",
        "expires_in": 1800,
        "user": user_ns,
    }
    monkeypatch.setattr(AuthService, "register_user", AsyncMock(return_value=token_payload))
    monkeypatch.setattr(
        AuthService,
        "authenticate_user",
        AsyncMock(side_effect=InvalidCredentialsError("Invalid email or password.")),
    )
    monkeypatch.setattr(AuthService, "refresh_tokens", AsyncMock(return_value=token_payload))

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. /register allows 2 then blocks 3rd with 429 (spoofed XFF ignored!)
            for i in range(2):
                r = await client.post(
                    "/api/v1/auth/register",
                    json={"email": f"u{i}@example.com", "password": "StrongPassword123!"},
                    headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
                )
                assert r.status_code == 201
                assert r.headers.get("X-RateLimit-Limit") == "2"

            blocked_reg = await client.post(
                "/api/v1/auth/register",
                json={"email": "u99@example.com", "password": "StrongPassword123!"},
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
            assert blocked_reg.status_code == 429
            assert blocked_reg.json()["error_code"] == "rate_limit_exceeded"
            assert int(blocked_reg.headers["Retry-After"]) >= 1
            assert blocked_reg.headers["X-RateLimit-Remaining"] == "0"

            # 2. /login allows 3 then blocks 4th cleanly with generic detail
            for i in range(3):
                r_login = await client.post(
                    "/api/v1/auth/login",
                    json={"email": f"nobody{i}@example.com", "password": "WrongPassword1!"},
                )
                assert r_login.status_code == 401

            blocked_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "WrongPassword1!"},
            )
            assert blocked_login.status_code == 429
            assert blocked_login.json() == {
                "detail": "Too many authentication attempts. Please try again later.",
                "error_code": "rate_limit_exceeded",
            }
            assert int(blocked_login.headers["Retry-After"]) >= 1

            # 3. /refresh allows 2 then blocks 3rd cleanly
            for _ in range(2):
                r_ref = await client.post(
                    "/api/v1/auth/refresh",
                    json={"refresh_token": "x" * 30},
                )
                assert r_ref.status_code == 200
            blocked_ref = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": "x" * 30},
            )
            assert blocked_ref.status_code == 429
    finally:
        main.app.dependency_overrides.clear()


async def test_login_account_rate_limit_across_distinct_ips_is_atomic_and_non_enumerating(monkeypatch):
    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "rate_limit_trusted_proxies", "127.0.0.1")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "5/minute")

    auth_calls = 0

    async def _fake_auth(**kwargs):
        nonlocal auth_calls
        auth_calls += 1
        await asyncio.sleep(0.01)
        raise InvalidCredentialsError("Invalid email or password.")

    monkeypatch.setattr(AuthService, "authenticate_user", _fake_auth)

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Fire 15 concurrent attempts against SAME account from 15 distinct client IPs
            async def _attempt(idx: int):
                return await client.post(
                    "/api/v1/auth/login",
                    json={"email": "  TARGET@Example.COM ", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
                )

            responses = await asyncio.gather(*(_attempt(i) for i in range(15)))
            statuses = [r.status_code for r in responses]
            assert statuses.count(401) == 5
            assert statuses.count(429) == 10
            assert auth_calls == 5

            # Nonexistent email must hit identical threshold cleanly (no user enumeration)
            r_other_ip = await client.post(
                "/api/v1/auth/login",
                json={"email": "TARGET@example.com", "password": "BadPassword1!"},
                headers={"X-Forwarded-For": "203.0.113.200"},
            )
            assert r_other_ip.status_code == 429

            # Rate limiting disabled toggle bypasses smoothly
            monkeypatch.setattr(settings, "rate_limit_enabled", False)
            r_disabled = await client.post(
                "/api/v1/auth/login",
                json={"email": "target@example.com", "password": "BadPassword1!"},
            )
            assert r_disabled.status_code == 401
    finally:
        main.app.dependency_overrides.clear()


async def test_authenticated_user_rate_limit_runs_after_jwt_verification(monkeypatch):
    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_authenticated_read", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_preauth_ip", "50/minute")

    uid = uuid4()
    active_user = SimpleNamespace(
        id=uid,
        email="rate-user@example.com",
        full_name="Rate User",
        is_active=True,
        created_at="2026-12-17T00:00:00Z",
        password_hash=hash_password("StrongPassword123!"),
    )
    mock_db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: active_user)
    )
    token = create_access_token(uid)

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Unauthenticated still gets 401 (does not get masked as 429 prematurely)
            anon_r = await client.get("/api/v1/auth/me")
            assert anon_r.status_code == 401

            # Authenticated gets 2 successes then deterministic 429
            for _ in range(2):
                ok_r = await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert ok_r.status_code == 200
                assert ok_r.headers.get("X-RateLimit-Limit") == "2"

            limited_r = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert limited_r.status_code == 429
            assert int(limited_r.headers["Retry-After"]) >= 1
    finally:
        main.app.dependency_overrides.clear()


async def test_login_identity_extraction_and_malformed_oversized_ip_fallback(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "rate_limit_trusted_proxies", "127.0.0.1")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_malformed_login", "4/minute")

    secret_pw = "SuperSecretLoginPass!999"
    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    auth_calls = 0

    async def _fake_auth(**kwargs):
        nonlocal auth_calls
        auth_calls += 1
        raise InvalidCredentialsError("Invalid email or password.")

    monkeypatch.setattr(AuthService, "authenticate_user", _fake_auth)

    # Direct helper checks: valid normalized emails hash identically and never hold plaintext email
    async def _inspect(raw_bytes: bytes, content_length: str | None = None):
        hdrs = [(b"content-type", b"application/json")]
        if content_length is not None:
            hdrs.append((b"content-length", content_length.encode("ascii")))
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "headers": hdrs,
            "client": ("127.0.0.1", 54321),
        }

        async def _recv():
            return {"type": "http.request", "body": raw_bytes, "more_body": False}

        req = Request(scope, receive=_recv)
        return await _inspect_login_rate_identity(req)

    d1, o1 = await _inspect(b'{"email": "  Alice.Dev@Example.COM ", "password": "x"}')
    d2, o2 = await _inspect(b'{"email": "alice.dev@example.com", "password": "y"}')
    assert d1 is not None and d1 == d2 == _hash_identifier("alice.dev@example.com")
    assert o1 is False and o2 is False

    for bad_bytes in (
        b"",
        b"{malformed-json",
        b"email=alice@example.com",
        b'["alice@example.com"]',
        b"null",
        b"123",
        b'{"password": "missing-email"}',
        b'{"email": 12345, "password": "x"}',
        b'{"email": ["a@b.com"], "password": "x"}',
        b'{"email": true, "password": "x"}',
        b'{"email": "not-an-email", "password": "x"}',
        b"\xff\xfe" + b'{"email": "alice@example.com", "password": "x"}',
    ):
        d_bad, o_bad = await _inspect(bad_bytes)
        assert d_bad is None and o_bad is False

    oversized_bytes = (
        b'{"email": "alice@example.com", "password": "'
        + secret_pw.encode("ascii")
        + b'", "pad": "'
        + (b"a" * 70000)
        + b'"}'
    )
    d_big, o_big = await _inspect(oversized_bytes)
    assert d_big is None and o_big is True

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            attacker_hdr = {"X-Forwarded-For": "198.51.100.10"}
            # Send 4 distinct unparseable/malformed/oversized requests from IP 1 -> 422 or 413 (0 auth_calls!)
            bad_cases = [
                (
                    b'{"email": "alice@example.com", "password": "' + secret_pw.encode("ascii") + b'", bad',
                    "application/json",
                    422,
                ),
                (
                    b"email=alice@example.com&password=" + secret_pw.encode("ascii"),
                    "application/x-www-form-urlencoded",
                    422,
                ),
                (
                    b'["' + secret_pw.encode("ascii") + b'"]',
                    "application/json",
                    422,
                ),
                (
                    oversized_bytes,
                    "application/json",
                    413,
                ),
            ]
            for idx, (payload_bytes, ctype, expected_status) in enumerate(bad_cases):
                resp = await client.post(
                    "/api/v1/auth/login",
                    content=payload_bytes,
                    headers={**attacker_hdr, "Content-Type": ctype},
                )
                assert resp.status_code == expected_status
                assert secret_pw not in resp.text
                assert resp.headers.get("X-RateLimit-Limit") == "4"
                assert resp.headers.get("X-RateLimit-Remaining") == str(3 - idx)

            # 5th malformed attempt (e.g. invalid UTF-8) from IP 1 is blocked with 429 cleanly
            blocked_utf8 = await client.post(
                "/api/v1/auth/login",
                content=b"\xff\xfe" + secret_pw.encode("ascii"),
                headers={**attacker_hdr, "Content-Type": "application/json"},
            )
            assert blocked_utf8.status_code == 429
            assert blocked_utf8.json()["error_code"] == "rate_limit_exceeded"
            assert int(blocked_utf8.headers["Retry-After"]) >= 1
            assert blocked_utf8.headers["X-RateLimit-Remaining"] == "0"
            assert secret_pw not in blocked_utf8.text
            assert auth_calls == 0

            # Never uses a shared global fallback bucket: distinct IP 2 is NOT blocked!
            other_ip_hdr = {"X-Forwarded-For": "203.0.113.55"}
            r_other_bad = await client.post(
                "/api/v1/auth/login",
                content=b'{"password": "' + secret_pw.encode("ascii") + b'"}',
                headers={**other_ip_hdr, "Content-Type": "application/json"},
            )
            assert r_other_bad.status_code == 422
            assert r_other_bad.headers.get("X-RateLimit-Remaining") == "3"
            assert secret_pw not in r_other_bad.text

            r_other_valid = await client.post(
                "/api/v1/auth/login",
                json={"email": "bob@example.com", "password": "ValidFormatPassword1!"},
                headers=other_ip_hdr,
            )
            assert r_other_valid.status_code == 401
            assert auth_calls == 1

            # Storage keys must never contain plaintext emails or submitted passwords
            stored_keys_dump = " ".join(str(k) for k in _STORAGE.storage.keys())
            assert "alice.dev@example.com" not in stored_keys_dump
            assert "bob@example.com" not in stored_keys_dump
            assert secret_pw not in stored_keys_dump
    finally:
        main.app.dependency_overrides.clear()


async def test_multi_bucket_rejection_does_not_partially_consume_other_counters_and_concurrent_malformed_burst(
    monkeypatch,
):
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "rate_limit_trusted_proxies", "127.0.0.1")
    monkeypatch.setattr(settings, "rate_limit_auth_login", "6/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_malformed_login", "3/minute")

    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    monkeypatch.setattr(
        AuthService,
        "authenticate_user",
        AsyncMock(side_effect=InvalidCredentialsError("Invalid email or password.")),
    )

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Exhaust account bucket for victim@example.com via IP 1 (2/min)
            for _ in range(2):
                r = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "victim@example.com", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": "198.51.100.1"},
                )
                assert r.status_code == 401

            # 2. Send 5 requests for exhausted victim@example.com from fresh IP 2 (6/min IP limit).
            #    Stage A admits each request (consuming 1 IP slot each = 5/6 before body receipt)
            #    and rejects in Stage B (429). Verify IP 2 is NOT double-consumed: 1 slot remains!
            for _ in range(5):
                r_rej = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "VICTIM@example.com", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": "198.51.100.2"},
                )
                assert r_rej.status_code == 429

            r_ok_rem = await client.post(
                "/api/v1/auth/login",
                json={"email": "other0@example.com", "password": "BadPassword1!"},
                headers={"X-Forwarded-For": "198.51.100.2"},
            )
            assert r_ok_rem.status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "other99@example.com", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": "198.51.100.2"},
                )
            ).status_code == 429

            # Reverse Stage A -> Stage B protection: once IP 2 is exhausted at Stage A,
            # subsequent attempts targeting fresh innocent@example.com must NEVER consume innocent's account bucket!
            for _ in range(4):
                r_stage_a_block = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "innocent@example.com", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": "198.51.100.2"},
                )
                assert r_stage_a_block.status_code == 429
            for _ in range(2):
                r_innocent = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "innocent@example.com", "password": "BadPassword1!"},
                    headers={"X-Forwarded-For": "198.51.100.99"},
                )
                assert r_innocent.status_code == 401

            # Direct atomic multi-bucket evaluation (`enforce_login_rate_limit_bytes(..., include_ip=True)`)
            # tests all buckets before hitting any, so rejecting an exhausted secondary bucket
            # leaves the fresh IP bucket 100% untouched.
            from app.security.rate_limit import RateLimitExceededError

            fresh_req = _make_request(
                peer_host="127.0.0.1",
                headers={"X-Forwarded-For": "198.51.100.77"},
            )
            victim_body = b'{"email":"victim@example.com","password":"x"}'
            for _ in range(3):
                with pytest.raises(RateLimitExceededError):
                    await enforce_login_rate_limit_bytes(
                        fresh_req, victim_body, is_oversized=False, include_ip=True
                    )
            for idx in range(6):
                await enforce_login_rate_limit_bytes(
                    fresh_req,
                    f'{{"email":"clean{idx}@example.com","password":"x"}}'.encode("ascii"),
                    is_oversized=False,
                    include_ip=True,
                )

            # 3. Concurrent malformed burst at boundary from IP 3:
            #    Stage A admits 6 (6/6), rejecting 4; Stage B admits 3 (422) and rejects 3 (429).
            ip3 = {"X-Forwarded-For": "198.51.100.3"}

            async def _malformed_burst():
                return await client.post(
                    "/api/v1/auth/login",
                    content=b'{"email": 123}',
                    headers={**ip3, "Content-Type": "application/json"},
                )

            burst_resps = await asyncio.gather(*(_malformed_burst() for _ in range(10)))
            burst_codes = [r.status_code for r in burst_resps]
            assert burst_codes.count(422) == 3
            assert burst_codes.count(429) == 7

            # And on IP 4 with headroom (`auth_login_ip=6/min`, 4 concurrent malformed -> `3x422`, `1x429`),
            # Stage A consumes 1 IP slot per admitted request (never 2x), leaving 6 - 4 = 2 slots cleanly!
            ip4 = {"X-Forwarded-For": "198.51.100.4"}

            async def _malformed_small():
                return await client.post(
                    "/api/v1/auth/login",
                    content=b'{"email": 123}',
                    headers={**ip4, "Content-Type": "application/json"},
                )

            small_resps = await asyncio.gather(*(_malformed_small() for _ in range(4)))
            small_codes = [r.status_code for r in small_resps]
            assert small_codes.count(422) == 3
            assert small_codes.count(429) == 1
            for j in range(2):
                r_rem = await client.post(
                    "/api/v1/auth/login",
                    json={"email": f"legit{j}@example.com", "password": "BadPassword1!"},
                    headers=ip4,
                )
                assert r_rem.status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "legit99@example.com", "password": "BadPassword1!"},
                    headers=ip4,
                )
            ).status_code == 429
    finally:
        main.app.dependency_overrides.clear()


async def _run_raw_asgi(
    asgi_app, scope: dict, receive
) -> tuple[int, dict[str, str], bytes, list[dict]]:
    messages: list[dict] = []

    async def _send(message: dict) -> None:
        messages.append(message)

    await asgi_app(scope, receive, _send)
    if not messages:
        return 0, {}, b"", messages

    start = messages[0]
    headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in start.get("headers", [])
    }
    body = b"".join(m.get("body", b"") for m in messages if m.get("type") == "http.response.body")
    return int(start["status"]), headers, body, messages


def _login_asgi_scope(
    *,
    peer_host: str = "198.51.100.25",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> dict:
    base_headers = [(b"content-type", b"application/json")]
    if headers:
        base_headers.extend(headers)
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/auth/login",
        "raw_path": b"/api/v1/auth/login",
        "query_string": b"",
        "headers": base_headers,
        "client": (peer_host, 54321),
        "server": ("test", 80),
    }


async def test_two_stage_login_ip_admission_timeout_disconnect_and_chunked_streaming(
    monkeypatch,
):
    import json as _json

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_trust_proxy_headers", False)
    monkeypatch.setattr(settings, "rate_limit_auth_login", "2/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_login_account", "10/minute")
    monkeypatch.setattr(settings, "rate_limit_auth_malformed_login", "10/minute")
    monkeypatch.setattr(settings, "login_body_read_timeout_seconds", 0.05)

    mock_db = AsyncMock()

    async def _override_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_db)
    auth_calls: list[str] = []

    async def _fake_auth(*, email: str, password: str, db):
        auth_calls.append(email)
        raise InvalidCredentialsError("Invalid email or password.")

    monkeypatch.setattr(AuthService, "authenticate_user", _fake_auth)

    try:
        # 1. Order verification: Stage A IP admission runs BEFORE first receive()
        from app.security import rate_limit as rl_mod

        event_order: list[str] = []
        orig_stage_a = rl_mod.enforce_login_ip_admission

        async def _tracked_stage_a(request, response=None):
            event_order.append("stage_a")
            return await orig_stage_a(request, response=response)

        monkeypatch.setattr(main, "enforce_login_ip_admission", _tracked_stage_a)

        async def _recv_order():
            event_order.append("receive")
            return {
                "type": "http.request",
                "body": b'{"email":"Order@Example.COM","password":"ValidPassword123!"}',
                "more_body": False,
            }

        st, hdrs, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.11"), _recv_order
        )
        assert st == 401
        assert event_order == ["stage_a", "receive"]
        assert auth_calls == ["order@example.com"]
        assert hdrs["x-ratelimit-limit"] == "2"
        assert hdrs["x-ratelimit-remaining"] == "1"

        # Restore direct reference on main for subsequent assertions
        monkeypatch.setattr(main, "enforce_login_ip_admission", orig_stage_a)

        # 2. Valid chunked body without Content-Length consumes IP slot once (remaining -> 0)
        chunk_idx = 0
        chunk_payloads = [
            {"type": "http.request", "body": b'{"email":"Chunk@Example.COM",', "more_body": True},
            {"type": "http.request", "body": b'"password":"ValidPassword123!"}', "more_body": False},
        ]

        async def _recv_chunked_ok():
            nonlocal chunk_idx
            msg = chunk_payloads[chunk_idx]
            chunk_idx += 1
            return msg

        st2, hdrs2, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.11"), _recv_chunked_ok
        )
        assert st2 == 401
        assert auth_calls == ["order@example.com", "chunk@example.com"]
        assert hdrs2["x-ratelimit-limit"] == "2"
        assert hdrs2["x-ratelimit-remaining"] == "0"

        # 3. Exhausted IP quota rejects IMMEDIATELY at Stage A without ever awaiting receive()
        receive_touched = False
        hang_forever = asyncio.Event()

        async def _recv_must_not_run():
            nonlocal receive_touched
            receive_touched = True
            await hang_forever.wait()
            return {"type": "http.request", "body": b"{}", "more_body": False}

        st_429, hdrs_429, body_429, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.11"), _recv_must_not_run
        )
        assert st_429 == 429
        assert receive_touched is False
        assert int(hdrs_429["retry-after"]) >= 1
        assert hdrs_429["x-ratelimit-remaining"] == "0"
        assert _json.loads(body_429)["error_code"] == "rate_limit_exceeded"
        assert len(auth_calls) == 2

        # 4. Slow chunked login body terminates cleanly within timeout (HTTP 408) with zero leaked tasks
        stalled = asyncio.Event()
        cleanup_ran = False
        sent_first = False
        tasks_before = len(asyncio.all_tasks())

        async def _recv_stalled():
            nonlocal sent_first, cleanup_ran
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": b'{"email":"slow@e.com",', "more_body": True}
            try:
                await stalled.wait()
            finally:
                cleanup_ran = True
            return {"type": "http.request", "body": b"}", "more_body": False}

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        st_408, hdrs_408, body_408, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.12"), _recv_stalled
        )
        elapsed = loop.time() - t0
        assert st_408 == 408
        assert elapsed < 1.0
        assert cleanup_ran is True
        assert len(asyncio.all_tasks()) <= tasks_before
        assert _json.loads(body_408) == {
            "detail": "Request body timed out.",
            "error_code": "request_timeout",
        }
        assert hdrs_408["x-ratelimit-limit"] == "2"
        assert hdrs_408["x-ratelimit-remaining"] == "1"

        # 5. Slowloris trickle (slow repeated small chunks) also terminates cleanly at overall deadline,
        #    and repeated slowloris exhausts IP admission (2/2), so 3rd attempt fails Stage A before receive()!
        async def _recv_trickle():
            await asyncio.sleep(0.025)
            return {"type": "http.request", "body": b" ", "more_body": True}

        st_408_b, hdrs_408_b, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.12"), _recv_trickle
        )
        assert st_408_b == 408
        assert hdrs_408_b["x-ratelimit-remaining"] == "0"

        trickle_after_quota_touched = False

        async def _recv_after_slow_quota():
            nonlocal trickle_after_quota_touched
            trickle_after_quota_touched = True
            return {"type": "http.request", "body": b"{}", "more_body": False}

        st_429_slow, _, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.12"), _recv_after_slow_quota
        )
        assert st_429_slow == 429
        assert trickle_after_quota_touched is False

        # 6. Client disconnect before/mid-body MUST NOT continue into FastAPI or treat as empty login
        downstream_entered = False

        async def _spy_downstream(scope, receive, send):
            nonlocal downstream_entered
            downstream_entered = True

        middleware_only = main.RateLimitHeaderMiddleware(_spy_downstream)
        disconnect_steps = [
            [{"type": "http.disconnect"}],
            [
                {"type": "http.request", "body": b'{"email":', "more_body": True},
                {"type": "http.disconnect"},
            ],
        ]
        for seq in disconnect_steps:
            idx = 0

            async def _recv_disc():
                nonlocal idx
                m = seq[idx]
                idx += 1
                return m

            st_d, _, _, raw_msgs = await _run_raw_asgi(
                middleware_only, _login_asgi_scope(peer_host="198.51.100.13"), _recv_disc
            )
            assert st_d == 0
            assert raw_msgs == []
            assert downstream_entered is False

        # Confirm full app also never calls AuthService or touches auth_login_malformed_ip on disconnect
        idx_d = 0
        seq_d = [
            {"type": "http.request", "body": b'{"email":"disc@example.com",', "more_body": True},
            {"type": "http.disconnect"},
        ]

        async def _recv_app_disc():
            nonlocal idx_d
            m = seq_d[idx_d]
            idx_d += 1
            return m

        st_app_d, _, _, raw_msgs_d = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.14"), _recv_app_disc
        )
        assert st_app_d == 0
        assert raw_msgs_d == []
        assert len(auth_calls) == 2

        # 7. Chunked oversized payload WITHOUT Content-Length aborts mid-stream (never reads chunk 3) -> 413
        monkeypatch.setattr(settings, "rate_limit_auth_login", "5/minute")
        monkeypatch.setattr(settings, "rate_limit_auth_malformed_login", "2/minute")
        oversized_chunk_idx = 0
        third_chunk_read = False

        async def _recv_oversized_chunked():
            nonlocal oversized_chunk_idx, third_chunk_read
            oversized_chunk_idx += 1
            if oversized_chunk_idx == 1:
                return {"type": "http.request", "body": b'{"pad":"' + b"x" * 40000, "more_body": True}
            if oversized_chunk_idx == 2:
                return {"type": "http.request", "body": b"y" * 30000, "more_body": True}
            third_chunk_read = True
            return {"type": "http.request", "body": b'"}', "more_body": False}

        st_413, hdrs_413, body_413, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.15"), _recv_oversized_chunked
        )
        assert st_413 == 413
        assert third_chunk_read is False
        assert _json.loads(body_413)["error_code"] == "payload_too_large"
        assert hdrs_413["x-ratelimit-limit"] == "2"
        assert hdrs_413["x-ratelimit-remaining"] == "1"

        # 2nd malformed chunked request succeeds 422 (remaining -> 0); 3rd rejected at Stage B (429)
        async def _recv_bad_chunk():
            return {"type": "http.request", "body": b"{bad-json", "more_body": False}

        st_422_c, hdrs_422_c, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.15"), _recv_bad_chunk
        )
        assert st_422_c == 422
        assert hdrs_422_c["x-ratelimit-remaining"] == "0"

        st_429_mal, _, _, _ = await _run_raw_asgi(
            main.app, _login_asgi_scope(peer_host="198.51.100.15"), _recv_bad_chunk
        )
        assert st_429_mal == 429
    finally:
        main.app.dependency_overrides.clear()
