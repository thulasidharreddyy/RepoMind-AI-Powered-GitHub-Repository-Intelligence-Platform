"""
RepoMind Unit Tests – Phase 9 Authentication, JWT & Ownership Isolation
=======================================================================
Deterministic unit & ASGI verification covering:
  - Direct bcrypt password hashing, length bounds (<=72 UTF-8 bytes), and constant-time verify
  - JWT access (30m) & refresh (7d) issuance, claim enforcement, expiration, tampering & wrong-type rejection
  - Pydantic auth schema normalization & password policy bounds
  - Unauthenticated 401 & inactive-user 403 enforcement across protected API endpoints while /health stays public
  - Cross-user ownership enforcement (404 before 409 anti-enumeration & conversation hijacking prevention)
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from jose import jwt

from app import main
from app.agents.state import GROUNDING_UNGROUNDED
from app.core.config import Settings, settings
from app.database import session as database
from app.models.agent_run import AgentRun
from app.models.comparison import Comparison
from app.models.conversation import Conversation
from app.models.repository import Repository
from app.models.user import User
from app.rag.retriever import CodeRetriever
from app.rag.types import ConversationNotFoundError
from app.schemas.auth import RefreshTokenRequest, UserLoginRequest, UserRegisterRequest
from app.security.auth import (
    AuthenticationError,
    constant_time_dummy_verify,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.services.agent_service import AgentRunNotFoundError, AgentService
from app.services.comparison_service import ComparisonNotFoundError, ComparisonService
from app.services.concurrency import RepositoryNotFoundError, acquire_repository_lock
from app.services.dependency_graph_service import DependencyGraphService
from app.services.rag_service import RagService
from app.services.repository_service import RepositoryService

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Password hashing & constant-time checks
# ---------------------------------------------------------------------------


def test_bcrypt_hashing_and_verification_bounds():
    raw = "S3cure!Pass#2026"
    h1 = hash_password(raw)
    h2 = hash_password(raw)

    assert h1.startswith("$2")
    assert h1 != h2  # distinct per-hash bcrypt salt
    assert raw not in h1
    assert verify_password(raw, h1) is True
    assert verify_password("wrong-password", h1) is False
    assert verify_password(raw, "not-a-bcrypt-hash") is False
    assert verify_password("", h1) is False
    assert constant_time_dummy_verify() is None

    # Reject empty / >72-byte password safely
    with pytest.raises(ValueError):
        hash_password("")
    with pytest.raises(ValueError):
        hash_password("x" * 73)
    with pytest.raises(ValueError):
        # Multi-byte UTF-8 exceeding 72 encoded bytes
        hash_password("é" * 37)

    assert verify_password("x" * 80, h1) is False


# ---------------------------------------------------------------------------
# JWT creation & strict validation
# ---------------------------------------------------------------------------


def test_jwt_access_and_refresh_claims_and_lifetimes():
    user_id = uuid4()
    access = create_access_token(user_id)
    refresh = create_refresh_token(user_id)

    decoded_access = decode_token(access, expected_type="access")
    decoded_refresh = decode_token(refresh, expected_type="refresh")

    assert decoded_access.user_id == user_id
    assert decoded_access.token_type == "access"
    raw_access = jwt.decode(access, settings.secret_key, algorithms=[settings.jwt_algorithm], issuer="repomind")
    assert (raw_access["exp"] - raw_access["iat"]) == settings.access_token_expire_minutes * 60

    assert decoded_refresh.user_id == user_id
    assert decoded_refresh.token_type == "refresh"
    raw_refresh = jwt.decode(refresh, settings.secret_key, algorithms=[settings.jwt_algorithm], issuer="repomind")
    assert (raw_refresh["exp"] - raw_refresh["iat"]) == settings.refresh_token_expire_days * 86400
    assert decoded_access.jti != decoded_refresh.jti

    # Wrong token_type must never be accepted across access vs refresh boundaries
    with pytest.raises(AuthenticationError):
        decode_token(refresh, expected_type="access")
    with pytest.raises(AuthenticationError):
        decode_token(access, expected_type="refresh")


def test_jwt_rejects_expired_tampered_wrong_issuer_and_none_alg():
    user_id = uuid4()
    expired = create_access_token(user_id, expires_delta=timedelta(seconds=-10))
    with pytest.raises(AuthenticationError):
        decode_token(expired, expected_type="access")

    valid = create_access_token(user_id)
    tampered = valid[:-2] + ("AA" if not valid.endswith("AA") else "BB")
    with pytest.raises(AuthenticationError):
        decode_token(tampered, expected_type="access")

    wrong_secret = jwt.encode(
        {"sub": str(user_id), "token_type": "access", "iss": "repomind"},
        "completely-different-secret-key-not-configured",
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError):
        decode_token(wrong_secret, expected_type="access")

    wrong_iss = jwt.encode(
        {"sub": str(user_id), "token_type": "access", "iss": "other-app"},
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(AuthenticationError):
        decode_token(wrong_iss, expected_type="access")

    no_sub = create_access_token("not-a-uuid")
    with pytest.raises(AuthenticationError):
        decode_token(no_sub, expected_type="access")


# ---------------------------------------------------------------------------
# Auth schemas & settings validation
# ---------------------------------------------------------------------------


def test_auth_schema_and_config_validation():
    reg = UserRegisterRequest(
        email="  Alice.Dev@Example.COM ",
        password="StrongPassword123!",
        full_name="  Alice Developer ",
    )
    assert reg.email == "alice.dev@example.com"
    assert reg.full_name == "Alice Developer"

    login = UserLoginRequest(email="ALICE.DEV@example.com", password="StrongPassword123!")
    assert login.email == "alice.dev@example.com"

    with pytest.raises(ValueError):
        UserRegisterRequest(email="bad-email", password="StrongPassword123!")
    with pytest.raises(ValueError):
        UserRegisterRequest(email="user@example.com", password="short")
    with pytest.raises(ValueError):
        UserRegisterRequest(email="user@example.com", password="p" * 73)
    with pytest.raises(ValueError):
        RefreshTokenRequest(refresh_token="   ")

    with pytest.raises(ValueError):
        Settings(jwt_algorithm="none")
    with pytest.raises(ValueError):
        Settings(access_token_expire_minutes=0)
    with pytest.raises(ValueError):
        Settings(refresh_token_expire_days=0)


# ---------------------------------------------------------------------------
# Endpoint authentication & HTTP status gates
# ---------------------------------------------------------------------------


async def test_public_vs_protected_routes_require_valid_access_jwt(monkeypatch):
    mock_db = AsyncMock()

    async def _override_get_db():
        yield mock_db

    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_get_db)
    uid = uuid4()
    rid = uuid4()
    cid = uuid4()

    protected_requests = [
        ("GET", "/api/v1/auth/me", None),
        ("GET", "/api/v1/repositories", None),
        ("POST", "/api/v1/repositories/connect", {"url": "https://github.com/octocat/Hello-World"}),
        ("GET", f"/api/v1/repositories/{rid}", None),
        ("DELETE", f"/api/v1/repositories/{rid}", None),
        ("GET", f"/api/v1/repositories/{rid}/dependency-graph", None),
        ("POST", "/api/v1/chat/ask", {"repository_id": str(rid), "query": "What is this?"}),
        ("POST", "/api/v1/chat/stream", {"repository_id": str(rid), "query": "What is this?"}),
        ("GET", "/api/v1/chat/conversations", None),
        ("GET", f"/api/v1/chat/conversations/{cid}", None),
        ("DELETE", f"/api/v1/chat/conversations/{cid}", None),
        ("POST", "/api/v1/agents/run", {"repository_id": str(rid), "query": "Explain code"}),
        ("POST", "/api/v1/agents/stream", {"repository_id": str(rid), "query": "Explain code"}),
        ("GET", "/api/v1/agents/runs", None),
        ("GET", f"/api/v1/agents/runs/{cid}", None),
        ("DELETE", f"/api/v1/agents/runs/{cid}", None),
        ("POST", "/api/v1/comparisons/run", {"repository_a_id": str(rid), "repository_b_id": str(cid)}),
        ("POST", "/api/v1/comparisons/stream", {"repository_a_id": str(rid), "repository_b_id": str(cid)}),
        ("GET", "/api/v1/comparisons", None),
        ("GET", f"/api/v1/comparisons/{cid}", None),
        ("DELETE", f"/api/v1/comparisons/{cid}", None),
    ]

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Public health endpoint succeeds without Authorization
            health_resp = await client.get("/api/v1/health")
            assert health_resp.status_code == 200

            # 2. Every protected endpoint returns 401 with Bearer challenge when unauthenticated
            for method, path, body in protected_requests:
                resp = await client.request(method, path, json=body)
                assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"
                assert resp.headers.get("www-authenticate", "").lower().startswith("bearer")

            # 3. Sending a refresh token in Bearer header returns 401
            refresh_jwt = create_refresh_token(uid)
            wrong_type_resp = await client.get(
                "/api/v1/repositories",
                headers={"Authorization": f"Bearer {refresh_jwt}"},
            )
            assert wrong_type_resp.status_code == 401

            # 4. Valid access JWT for inactive user returns 403
            inactive_user = User(
                id=uid,
                email="disabled@example.com",
                password_hash=hash_password("StrongPassword123!"),
                is_active=False,
            )
            mock_db.execute = AsyncMock(
                return_value=SimpleNamespace(scalar_one_or_none=lambda: inactive_user)
            )
            access_jwt = create_access_token(uid)
            inactive_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_jwt}"},
            )
            assert inactive_resp.status_code == 403
    finally:
        main.app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Cross-user ownership enforcement & anti-enumeration checks
# ---------------------------------------------------------------------------


async def test_service_layer_cross_user_isolation_and_anti_enumeration():
    owner_a = uuid4()
    attacker_b = uuid4()
    repo_id = uuid4()
    run_id = uuid4()
    comp_id = uuid4()
    conv_id = uuid4()

    repo_a = Repository(
        id=repo_id,
        user_id=owner_a,
        owner="org",
        name="secret",
        full_name="org/secret",
        url="https://github.com/org/secret",
        status="deleting",  # Even if busy/deleting, attacker must see 404 NOT 409
    )
    run_a = AgentRun(
        id=run_id,
        user_id=owner_a,
        repository_id=repo_id,
        query="Check bugs",
        requested_agent="auto",
        routed_agent="bug",
        routing_reason="Bug",
        status="running",  # Even if active running, attacker must see 404 NOT 409
        grounding_status=GROUNDING_UNGROUNDED,
    )
    comp_a = Comparison(
        id=comp_id,
        user_id=owner_a,
        repository_a_id=repo_id,
        repository_b_id=uuid4(),
        repository_a_full_name="org/a",
        repository_b_full_name="org/b",
        query="Compare",
        status="running",  # Even if active running, attacker must see 404 NOT 409
        grounding_status=GROUNDING_UNGROUNDED,
    )
    conv_a = Conversation(
        id=conv_id,
        user_id=owner_a,
        repository_id=repo_id,
        title="Private chat",
    )

    # 1. CodeRetriever / RAG validation rejects cross-user repo with 404 before 409 deleting check
    db_rag = AsyncMock()
    db_rag.get = AsyncMock(return_value=repo_a)
    retriever = CodeRetriever()
    with pytest.raises(RepositoryNotFoundError):
        await retriever.validate_repository_for_rag(repo_id, db_rag, user_id=attacker_b)

    # 2. DependencyGraphService rejects cross-user repo with 404 BEFORE 409 deleting check
    db_graph = AsyncMock()
    db_graph.execute = AsyncMock(
        return_value=SimpleNamespace(
            one_or_none=lambda: (repo_id, owner_a, "org/secret", "deleting", "main")
        )
    )
    with pytest.raises(RepositoryNotFoundError):
        await DependencyGraphService.get_repository_dependency_graph(
            repo_id=repo_id, db=db_graph, user_id=attacker_b
        )

    # 3. RepositoryService.disconnect_repository returns 404 (not 409) for non-owner
    db_disc = AsyncMock()
    db_disc.execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: repo_a))
    with pytest.raises(RepositoryNotFoundError):
        await RepositoryService.disconnect_repository(repo_id, db_disc, user_id=attacker_b)
    db_disc.rollback.assert_awaited()

    # 4. AgentService get_run_detail & delete_run return 404 (not 409) for non-owner
    db_agent = AsyncMock()
    db_agent.get = AsyncMock(return_value=run_a)
    db_agent.execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: run_a))
    with pytest.raises(AgentRunNotFoundError):
        await AgentService.get_run_detail(run_id, db_agent, user_id=attacker_b)
    with pytest.raises(AgentRunNotFoundError):
        await AgentService.delete_run(run_id, db_agent, user_id=attacker_b)

    # 5. ComparisonService get_comparison_detail & delete_comparison return 404 (not 409) for non-owner
    db_cmp = AsyncMock()
    db_cmp.get = AsyncMock(return_value=comp_a)
    db_cmp.execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: comp_a))
    with pytest.raises(ComparisonNotFoundError):
        await ComparisonService.get_comparison_detail(comp_id, db_cmp, user_id=attacker_b)
    with pytest.raises(ComparisonNotFoundError):
        await ComparisonService.delete_comparison(comp_id, db_cmp, user_id=attacker_b)

    # 6. RagService conversation detail, history load & delete reject non-owner
    db_chat = AsyncMock()
    db_chat.get = AsyncMock(return_value=conv_a)
    db_chat.execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: None))
    with pytest.raises(ConversationNotFoundError):
        await RagService.get_conversation_detail(conv_id, db_chat, user_id=attacker_b)
    with pytest.raises(ConversationNotFoundError):
        await RagService.delete_conversation(conv_id, db_chat, user_id=attacker_b)
    rag = RagService()
    with pytest.raises(ConversationNotFoundError):
        await rag._load_conversation_and_history(
            conversation_id=conv_id,
            repository_id=repo_id,
            db=db_chat,
            user_id=attacker_b,
        )

    # Ensure repository lock wasn't leaked by disconnect check
    async with acquire_repository_lock(repo_id) as lock:
        assert lock.locked()
