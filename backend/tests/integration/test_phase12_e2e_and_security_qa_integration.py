"""
RepoMind Integration QA Suite – Phase 12 End-to-End Lifecycle & Security Penetration
==================================================================================
Verifies end-to-end against isolated PostgreSQL 16 (`repomind_test`), real Tree-sitter
AST extraction, real CPU `BAAI/bge-small-en-v1.5` embeddings, persistent ChromaDB, and
real FastAPI + ASGI SSE endpoints:
  1. Complete register -> login -> refresh -> /me -> connect two repos -> background ingest
     -> Tree-sitter parse -> BGE embedding sync -> semantic retrieve / RAG ask & SSE stream
     with validated citations -> history reload -> dependency graph -> LangGraph agent run
     -> A/B comparison -> repository deletion & historical snapshot retention.
  2. Penetration & isolation matrix: SSRF connection rejection, auth bypass, cross-user IDOR
     (`404` before `409`/`400`), path/prefix traversal, and `422` secret-echo exclusion.
"""

import json
import re
import socket
import uuid

from langchain_core.messages import AIMessage, AIMessageChunk
import pytest
from sqlalchemy import text

from app.core.config import settings
from app.github.client import GitHubClient, GitTreeResult
from app.models.repository import Repository, RepositoryFile
from app.vector_store.chroma_store import get_vector_store, reset_vector_store_cache

pytestmark = pytest.mark.integration

_CITATION_IN_PROMPT_RE = re.compile(r"\[([A-Za-z0-9_./-]+:\d+-\d+)\]")
_AB_CITATION_RE = re.compile(r"\[(A|B):([A-Za-z0-9_./-]+:\d+-\d+)\]")

PY_AUTH_SOURCE = (
    '"""JWT verification and secret helper utilities."""\n'
    "import hashlib\n\n"
    "def verify_jwt_token(raw_token: str) -> dict:\n"
    '    """Verify token structure cleanly before returning user claims."""\n'
    "    if not raw_token or '.' not in raw_token:\n"
    "        raise ValueError('Malformed token')\n"
    "    return {'sub': 'user-1', 'verified': True}\n\n"
    "def hash_api_secret(secret: str) -> str:\n"
    "    return hashlib.sha256(secret.encode('utf-8')).hexdigest()\n"
)

PY_ROUTES_SOURCE = (
    '"""FastAPI route bindings calling auth helpers."""\n'
    "from app.auth import verify_jwt_token\n\n"
    "def handle_authenticated_request(bearer_token: str) -> dict:\n"
    "    claims = verify_jwt_token(bearer_token)\n"
    "    return {'status': 'ok', 'subject': claims['sub']}\n"
)

TS_SESSION_SOURCE = (
    "export interface AuthHeader {\n"
    "  Authorization: string;\n"
    "}\n\n"
    "export function buildSessionHeader(token: string): AuthHeader {\n"
    "  return { Authorization: `Bearer ${token}` };\n"
    "}\n"
)

TS_CLIENT_SOURCE = (
    "import { buildSessionHeader } from './session';\n\n"
    "export function prepareUserRequest(token: string): Record<string, string> {\n"
    "  const hdr = buildSessionHeader(token);\n"
    "  return { ...hdr };\n"
    "}\n"
)


def _install_dynamic_prompt_chat_model(monkeypatch):
    """
    Patch ChatOllama at the transport boundary so RagService, AgentService, and
    ComparisonService run completely unmodified while emitting exact valid citations
    discovered dynamically inside `<code_context>` / `<repo_a_context>` / `<repo_b_context>`.
    """
    from langchain_ollama import ChatOllama

    def _synthesize(messages) -> str:
        user_msg = str(getattr(messages[-1], "content", ""))
        sys_msg = "\n".join(str(getattr(m, "content", "")) for m in messages[:-1])
        if "<repo_a_context>" in user_msg or "[A:" in user_msg:
            matches_a = [m for m in _AB_CITATION_RE.findall(user_msg) if m[0] == "A"]
            matches_b = [m for m in _AB_CITATION_RE.findall(user_msg) if m[0] == "B"]
            cite_a = f"[A:{matches_a[0][1]}]" if matches_a else "No Repository A source"
            cite_b = f"[B:{matches_b[0][1]}]" if matches_b else "No Repository B source"
            return (
                "## Tech Stack\n"
                f"Repository A provides Python token verification helpers {cite_a}, whereas Repository B builds TypeScript Bearer headers {cite_b}.\n\n"
                "## File Structure\n"
                f"Repository A organizes code under `app/` {cite_a} while Repository B places modules under `src/` {cite_b}.\n\n"
                "## Architecture Patterns\n"
                f"Both codebases isolate auth helpers {cite_a} cleanly from client wrappers {cite_b}.\n\n"
                "## Code Conventions\nTyped signatures and explicit validation are maintained cleanly.\n\n"
                "## Key Similarities\nFocused authentication helper boundaries.\n\n"
                "## Key Differences\nPython backend token validation vs TypeScript client header formatting.\n\n"
                "## Trade-offs\nServer token verification enforces trust while client builders standardize headers."
            )

        ctx_match = re.search(r"<code_context>(.*?)</code_context>", user_msg, re.DOTALL)
        ctx_body = ctx_match.group(1) if ctx_match else user_msg
        cites = _CITATION_IN_PROMPT_RE.findall(ctx_body)
        cite = f"[{cites[0]}]" if cites else ""
        if "[evidence_supported]" in sys_msg or "[confirmed_defect]" in sys_msg:
            return (
                "## Architecture Overview\n"
                f"- [evidence_supported] Request routing delegates JWT validation directly to auth helpers at {cite}.\n"
            )
        return f"Verified token and request behavior grounded in {cite}.\n\nSources Cited:\n- {cite}"

    async def _fake_ainvoke(self, messages, *args, **kwargs):
        text_out = _synthesize(messages)
        return AIMessage(
            content=text_out,
            usage_metadata={"input_tokens": 180, "output_tokens": 45, "total_tokens": 225},
        )

    async def _fake_astream(self, messages, *args, **kwargs):
        text_out = _synthesize(messages)
        mid = max(1, len(text_out) // 2)
        yield AIMessageChunk(content=text_out[:mid])
        yield AIMessageChunk(
            content=text_out[mid:],
            usage_metadata={"input_tokens": 185, "output_tokens": 45, "total_tokens": 230},
        )

    monkeypatch.setattr(ChatOllama, "ainvoke", _fake_ainvoke)
    monkeypatch.setattr(ChatOllama, "astream", _fake_astream)


@pytest.mark.asyncio
async def test_phase12_complete_register_to_compare_lifecycle_pg(
    anon_client, db_session, tmp_path, monkeypatch
):
    """
    Full end-to-end API workflow across Phases 1–11 against isolated PostgreSQL 16 (`repomind_test`),
    real Tree-sitter AST parsing, real `BAAI/bge-small-en-v1.5` CPU embeddings, and ChromaDB.
    """
    reset_vector_store_cache()
    chroma_dir = tmp_path / "phase12_chroma"
    chroma_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "chroma_persist_dir", str(chroma_dir))
    monkeypatch.setattr(settings, "rate_limit_enabled", True)

    _install_dynamic_prompt_chat_model(monkeypatch)

    repo_files_map = {
        "py-service": {
            "language": "Python",
            "tree": [
                {"path": "app/auth.py", "size": len(PY_AUTH_SOURCE), "sha": "p12_py_auth", "type": "blob"},
                {"path": "app/routes.py", "size": len(PY_ROUTES_SOURCE), "sha": "p12_py_routes", "type": "blob"},
                {"path": "README.md", "size": 24, "sha": "p12_py_readme", "type": "blob"},
            ],
            "blobs": {
                "p12_py_auth": (PY_AUTH_SOURCE, False),
                "p12_py_routes": (PY_ROUTES_SOURCE, False),
                "p12_py_readme": ("# Python Auth Service\n", False),
            },
        },
        "ts-web": {
            "language": "TypeScript",
            "tree": [
                {"path": "src/session.ts", "size": len(TS_SESSION_SOURCE), "sha": "p12_ts_session", "type": "blob"},
                {"path": "src/client.ts", "size": len(TS_CLIENT_SOURCE), "sha": "p12_ts_client", "type": "blob"},
            ],
            "blobs": {
                "p12_ts_session": (TS_SESSION_SOURCE, False),
                "p12_ts_client": (TS_CLIENT_SOURCE, False),
            },
        },
    }

    async def fake_meta(self, owner, repo):
        spec = repo_files_map[repo]
        return {
            "name": repo,
            "owner": owner,
            "full_name": f"{owner}/{repo}",
            "description": f"Phase 12 E2E {repo}",
            "url": f"https://github.com/{owner}/{repo}",
            "default_branch": "main",
            "is_private": False,
            "language": spec["language"],
            "stars_count": 12,
            "forks_count": 3,
            "open_issues_count": 1,
            "size_kb": 42,
        }

    async def fake_commit(self, owner, repo, branch):
        return {"sha": f"sha_{repo}_head", "message": "Phase 12 fixture", "date": "2026-12-17T00:00:00Z"}

    async def fake_tree(self, owner, repo, commit_sha):
        return GitTreeResult(
            files=repo_files_map[repo]["tree"],
            complete=True,
            truncated=False,
            mode="recursive",
        )

    async def fake_blob(self, owner, repo, file_sha):
        return repo_files_map[repo]["blobs"][file_sha]

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", fake_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", fake_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", fake_tree)
    monkeypatch.setattr(GitHubClient, "get_blob_content", fake_blob)

    email = f"p12-e2e-{uuid.uuid4().hex[:8]}@example.com"
    password = "Phase12StrongPassword!"
    repo_a_id: str | None = None
    repo_b_id: str | None = None
    conv_id: str | None = None
    run_id: str | None = None
    cmp_id: str | None = None

    try:
        # 1. Register -> Login -> Refresh -> Profile /me
        reg = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Phase12 E2E"},
        )
        assert reg.status_code == 201, reg.text

        login = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert login.status_code == 200
        tokens = login.json()

        ref = await anon_client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tokens["refresh_token"]},
        )
        assert ref.status_code == 200
        auth_headers = {"Authorization": f"Bearer {ref.json()['access_token']}"}

        me = await anon_client.get("/api/v1/auth/me", headers=auth_headers)
        assert me.status_code == 200
        assert me.json()["email"] == email

        # 2. Connect Repo A (Python) -> verify ingestion & Tree-sitter parsing
        c_a = await anon_client.post(
            "/api/v1/repositories/connect",
            json={"url": "https://github.com/p12-org/py-service"},
            headers=auth_headers,
        )
        assert c_a.status_code == 201, c_a.text
        repo_a_id = c_a.json()["id"]

        st_a = await anon_client.get(f"/api/v1/repositories/{repo_a_id}/status", headers=auth_headers)
        assert st_a.status_code == 200 and st_a.json()["status"] == "ready"

        tree_a = await anon_client.get(f"/api/v1/repositories/{repo_a_id}/tree", headers=auth_headers)
        assert tree_a.status_code == 200
        file_a = await anon_client.get(
            f"/api/v1/repositories/{repo_a_id}/files/app/auth.py", headers=auth_headers
        )
        assert file_a.status_code == 200 and "verify_jwt_token" in file_a.json()["content"]

        # Re-analyze & sync BGE embeddings to persistent ChromaDB
        an_a = await anon_client.post(
            f"/api/v1/repositories/{repo_a_id}/analyze", headers=auth_headers
        )
        assert an_a.status_code == 200 and an_a.json()["total_code_units"] >= 3

        emb_a = await anon_client.post(
            f"/api/v1/repositories/{repo_a_id}/embeddings", headers=auth_headers
        )
        assert emb_a.status_code == 200 and emb_a.json()["newly_embedded_units"] >= 3

        emb_stat = await anon_client.get(
            f"/api/v1/repositories/{repo_a_id}/embeddings", headers=auth_headers
        )
        assert emb_stat.status_code == 200 and emb_stat.json()["embedding_status"] == "ready" and emb_stat.json()["embedded_units"] >= 3

        # 3. Semantic retrieve -> RAG /ask -> SSE /stream -> persisted history verification
        ret_a = await anon_client.post(
            "/api/v1/chat/retrieve",
            json={"repository_id": repo_a_id, "query": "How does verify_jwt_token check tokens?"},
            headers=auth_headers,
        )
        assert ret_a.status_code == 200 and len(ret_a.json()["sources"]) >= 1

        ask_a = await anon_client.post(
            "/api/v1/chat/ask",
            json={"repository_id": repo_a_id, "query": "How does verify_jwt_token check tokens?"},
            headers=auth_headers,
        )
        assert ask_a.status_code == 200, ask_a.text
        ask_json = ask_a.json()
        conv_id = ask_json["conversation_id"]
        assert ask_json["grounded"] is True
        assert ask_json["abstained"] is False
        assert any(s["cited_in_answer"] is True and s["included_in_prompt"] is True for s in ask_json["sources"])

        stream_a = await anon_client.post(
            "/api/v1/chat/stream",
            json={
                "repository_id": repo_a_id,
                "conversation_id": conv_id,
                "query": "What does handle_authenticated_request return?",
            },
            headers=auth_headers,
        )
        assert stream_a.status_code == 200
        assert stream_a.headers["content-type"].startswith("text/event-stream")
        assert "X-RateLimit-Limit" in stream_a.headers
        assert "event: done" in stream_a.text

        conv_detail = await anon_client.get(
            f"/api/v1/chat/conversations/{conv_id}", headers=auth_headers
        )
        assert conv_detail.status_code == 200
        assert len(conv_detail.json()["messages"]) == 4

        # 4. Dependency Graph & Mermaid visualization
        graph_a = await anon_client.get(
            f"/api/v1/repositories/{repo_a_id}/dependency-graph", headers=auth_headers
        )
        assert graph_a.status_code == 200
        graph_json = graph_a.json()
        assert any(
            e["source"] == "file:app/routes.py" and e["target"] == "file:app/auth.py"
            for e in graph_json["edges"]
        )
        assert "flowchart LR" in graph_json["mermaid_diagram"]

        # 5. LangGraph Agent run & persistence
        agent_r = await anon_client.post(
            "/api/v1/agents/run",
            json={
                "repository_id": repo_a_id,
                "query": "Review architecture imports between routes and auth helpers",
                "requested_agent": "architecture",
            },
            headers=auth_headers,
        )
        assert agent_r.status_code == 200, agent_r.text
        agent_json = agent_r.json()
        run_id = agent_json["run_id"]
        assert agent_json["routed_agent"] == "architecture"
        assert agent_json["grounded"] is True

        run_detail = await anon_client.get(
            f"/api/v1/agents/runs/{run_id}", headers=auth_headers
        )
        assert run_detail.status_code == 200 and run_detail.json()["id"] == run_id

        # 6. Connect Repo B (TypeScript) -> sync embeddings -> Multi-Repo Comparison
        c_b = await anon_client.post(
            "/api/v1/repositories/connect",
            json={"url": "https://github.com/p12-org/ts-web"},
            headers=auth_headers,
        )
        assert c_b.status_code == 201
        repo_b_id = c_b.json()["id"]
        assert (
            await anon_client.post(f"/api/v1/repositories/{repo_b_id}/embeddings", headers=auth_headers)
        ).status_code == 200

        cmp_r = await anon_client.post(
            "/api/v1/comparisons/run",
            json={"repository_a_id": repo_a_id, "repository_b_id": repo_b_id},
            headers=auth_headers,
        )
        assert cmp_r.status_code == 200, cmp_r.text
        cmp_json = cmp_r.json()
        cmp_id = cmp_json["id"]
        assert cmp_json["grounded"] is True
        assert cmp_json["grounding_status"] == "grounded"
        assert {s["repository_side"] for s in cmp_json["sources"]} >= {"A", "B"}

        # 7. Disconnect Repo B -> Comparison snapshot survives cleanly (ON DELETE SET NULL)
        del_b = await anon_client.delete(
            f"/api/v1/repositories/{repo_b_id}", headers=auth_headers
        )
        assert del_b.status_code == 204
        repo_b_id = None

        cmp_after = await anon_client.get(
            f"/api/v1/comparisons/{cmp_id}", headers=auth_headers
        )
        assert cmp_after.status_code == 200
        assert cmp_after.json()["repository_b_id"] is None
        assert cmp_after.json()["repository_b_full_name"] == "p12-org/ts-web"

        # 8. Disconnect Repo A cleanly & confirm Chroma collection removed
        del_a = await anon_client.delete(
            f"/api/v1/repositories/{repo_a_id}", headers=auth_headers
        )
        assert del_a.status_code == 204
        deleted_repo_uuid = uuid.UUID(repo_a_id)
        repo_a_id = None
        assert get_vector_store().count_vectors(deleted_repo_uuid) == 0
    finally:
        reset_vector_store_cache()
        if cmp_id:
            await db_session.execute(text("DELETE FROM comparisons WHERE id = :id"), {"id": cmp_id})
        if run_id:
            await db_session.execute(text("DELETE FROM agent_runs WHERE id = :id"), {"id": run_id})
        if conv_id:
            await db_session.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conv_id})
        for rid in (repo_a_id, repo_b_id):
            if rid:
                await db_session.execute(text("DELETE FROM repositories WHERE id = :id"), {"id": rid})
        await db_session.execute(text("DELETE FROM users WHERE email = :email"), {"email": email})
        await db_session.commit()


@pytest.mark.asyncio
async def test_phase12_security_penetration_matrix_pg(
    client, second_user_client, test_user, second_user, db_session, monkeypatch
):
    """
    Real PostgreSQL 16 + HTTP penetration QA check:
      - SSRF & DNS rebinding rejected cleanly on POST /repositories/connect (0 rows created)
      - Cross-user IDOR attempts return uniform 404 BEFORE 409/400 across ALL resources
      - Owned path traversal returns 400; 422 validation responses never echo secrets/PATs
    """
    monkeypatch.setattr(settings, "rate_limit_enabled", False)

    # 1. SSRF connect attempts never insert rows
    for ssrf_url in (
        "http://github.com/octocat/Hello-World",
        "https://127.0.0.1/octocat/Hello-World",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/octocat/Hello-World",
        "https://user:secret@github.com/octocat/Hello-World",
        "https://github.com/octocat/../admin",
    ):
        r = await client.post("/api/v1/repositories/connect", json={"url": ssrf_url})
        assert r.status_code == 400, f"SSRF not blocked for {ssrf_url}: {r.status_code}"

    # Simulated DNS rebinding for github.com resolving to loopback
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))
        ],
    )
    r_rebind = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/octocat/Hello-World"},
    )
    assert r_rebind.status_code == 400
    assert "restricted network range" in r_rebind.json()["detail"]

    # 2. Seed User A's owned repo in PG (including busy deleting status variant) and User B's repo
    repo_a = Repository(
        user_id=test_user.id,
        owner="p12-sec",
        name=f"alpha-{uuid.uuid4().hex[:6]}",
        full_name=f"p12-sec/alpha-{uuid.uuid4().hex[:6]}",
        url=f"https://github.com/p12-sec/alpha-{uuid.uuid4().hex[:6]}",
        status="ready",
    )
    repo_b = Repository(
        user_id=second_user.id,
        owner="p12-sec",
        name=f"beta-{uuid.uuid4().hex[:6]}",
        full_name=f"p12-sec/beta-{uuid.uuid4().hex[:6]}",
        url=f"https://github.com/p12-sec/beta-{uuid.uuid4().hex[:6]}",
        status="ready",
        embedding_status="ready",
        embedded_units_count=1,
    )
    db_session.add_all([repo_a, repo_b])
    await db_session.flush()
    db_session.add(
        RepositoryFile(
            repository_id=repo_a.id,
            path="app/main.py",
            size_bytes=18,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content="print('sec-qa')\n",
        )
    )
    await db_session.commit()

    try:
        # User B trying traversal or cross-repo actions against User A's UUID gets 404 (not 400/403/409)
        for method, path, body in (
            ("GET", f"/api/v1/repositories/{repo_a.id}", None),
            ("GET", f"/api/v1/repositories/{repo_a.id}/tree", None),
            ("GET", f"/api/v1/repositories/{repo_a.id}/files/%2e%2e/etc/passwd", None),
            ("POST", f"/api/v1/repositories/{repo_a.id}/analyze", None),
            ("POST", f"/api/v1/repositories/{repo_a.id}/embeddings", None),
            ("GET", f"/api/v1/repositories/{repo_a.id}/dependency-graph", None),
            ("DELETE", f"/api/v1/repositories/{repo_a.id}", None),
            ("POST", "/api/v1/chat/ask", {"repository_id": str(repo_a.id), "query": "leak?"}),
            ("POST", "/api/v1/agents/run", {"repository_id": str(repo_a.id), "query": "leak?"}),
            (
                "POST",
                "/api/v1/comparisons/run",
                {"repository_a_id": str(repo_b.id), "repository_b_id": str(repo_a.id)},
            ),
        ):
            r_idor = await second_user_client.request(method, path, json=body)
            assert r_idor.status_code == 404, (
                f"IDOR leaked {r_idor.status_code} on {method} {path}: {r_idor.text}"
            )

        # Even if repo_a is in `deleting` state (which gives owner 409), cross-user gets 404 first!
        repo_a.status = "deleting"
        await db_session.commit()
        assert (
            await client.post(f"/api/v1/repositories/{repo_a.id}/analyze")
        ).status_code == 409
        assert (
            await second_user_client.post(f"/api/v1/repositories/{repo_a.id}/analyze")
        ).status_code == 404

        repo_a.status = "ready"
        await db_session.commit()

        # Owner traversal returns 400 safely
        assert (
            await client.get(f"/api/v1/repositories/{repo_a.id}/files/%2e%2e/etc/passwd")
        ).status_code == 400

        # Invalid schema inputs NEVER echo sensitive tokens/passwords
        secret_pat = "ghp_Phase12SecretMustNotEcho123"
        r_422 = await client.post(
            "/api/v1/repositories/connect",
            json={"url": "   ", "token": secret_pat},
        )
        assert r_422.status_code == 422
        assert secret_pat not in r_422.text
    finally:
        await db_session.execute(
            text("DELETE FROM repositories WHERE id IN (:a, :b)"),
            {"a": str(repo_a.id), "b": str(repo_b.id)},
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_phase12_rest_to_git_fallback_ssrf_pinning_and_rollback(
    client, test_user, db_session, monkeypatch, tmp_path
):
    """
    Exercise the full REST-to-Git fallback path in RepositoryService.ingest_repository:
      1. REST tree fetch hits unauthenticated 429 rate limit -> falls back to GitService.
      2. Real Git CLI clones over PinnedGitConnectProxy + OpenSSL TLS with a DNS-rebinding trap
         (second getaddrinfo call returns 127.0.0.1) and indexes files + AST code units in PG.
      3. Prohibited rebind DNS / failed fallback cleans partial RepositoryFile rows and leaves repo
         in clean error state without partial artifacts.
    """
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import os
    import ssl
    import subprocess
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from sqlalchemy import select

    from app.github.client import GitHubRateLimitError
    from app.github.git_service import GitService, PinnedGitConnectProxy
    from app.models.code_unit import CodeUnit
    from app.services.repository_service import ingest_repository_task

    # Build ephemeral local TLS Git Smart-HTTP repo
    work_repo = tmp_path / "work"
    bare_repo = tmp_path / "bare.git"
    (work_repo / "app").mkdir(parents=True)
    (work_repo / "app" / "fallback.py").write_text(
        "def verify_fallback_flow(value: str) -> str:\n    return value.strip()\n",
        encoding="utf-8",
    )
    git_env = os.environ.copy()
    git_env.update(
        {
            "GIT_AUTHOR_NAME": "RepoMind QA",
            "GIT_AUTHOR_EMAIL": "qa@repomind.local",
            "GIT_COMMITTER_NAME": "RepoMind QA",
            "GIT_COMMITTER_EMAIL": "qa@repomind.local",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    subprocess.run(["git", "init"], cwd=work_repo, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "add", "app/fallback.py"], cwd=work_repo, env=git_env, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-m", "fallback init"],
        cwd=work_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "clone", "--bare", str(work_repo), str(bare_repo)],
        env=git_env,
        check=True,
        capture_output=True,
    )

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "github.com")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("github.com")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "github_cert.pem"
    key_path = tmp_path / "github_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )

    class _GitSmartHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return None

        def _reply(self, status: int, content_type: str, payload: bytes):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if "service=git-upload-pack" in self.path:
                proc = subprocess.run(
                    ["git", "upload-pack", "--stateless-rpc", "--advertise-refs", str(bare_repo)],
                    capture_output=True,
                    check=True,
                )
                hdr = b"# service=git-upload-pack\n"
                pkt = f"{len(hdr) + 4:04x}".encode("ascii") + hdr + b"0000"
                self._reply(200, "application/x-git-upload-pack-advertisement", pkt + proc.stdout)
                return
            self._reply(404, "text/plain", b"not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            proc = subprocess.run(
                ["git", "upload-pack", "--stateless-rpc", str(bare_repo)],
                input=body,
                capture_output=True,
                check=True,
            )
            self._reply(200, "application/x-git-upload-pack-result", proc.stdout)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _GitSmartHandler)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
    tls_port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    dialed_targets: list[tuple[str, int]] = []
    dns_in_fallback: list[str] = []
    trap_active = {"enabled": False, "rebind_all": False}

    def _getaddrinfo_trap(host, port, *args, **kwargs):
        if trap_active["rebind_all"]:
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", int(port or 443)))]
        if trap_active["enabled"] and host == "github.com":
            dns_in_fallback.append(host)
            if len(dns_in_fallback) > 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", int(port or 443)))]
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("140.82.121.4", int(port or 443)))]

    orig_clone_iter = GitService.clone_and_iter_batches.__func__

    @classmethod
    def _traced_clone_iter(cls, canonical_url, owner, repo_name, token=None, batch_size=None):
        dns_in_fallback.clear()
        trap_active["enabled"] = True
        try:
            yield from orig_clone_iter(cls, canonical_url, owner, repo_name, token=token, batch_size=batch_size)
        finally:
            trap_active["enabled"] = False

    async def _mock_meta(self, owner: str, repo: str):
        return {
            "name": repo,
            "owner": owner,
            "full_name": f"{owner}/{repo}",
            "description": "REST fallback test repo",
            "url": f"https://github.com/{owner}/{repo}",
            "default_branch": "main",
            "is_private": False,
            "language": "Python",
            "stars_count": 1,
            "forks_count": 0,
            "open_issues_count": 0,
            "size_kb": 4,
        }

    async def _mock_commit(self, owner: str, repo: str, branch: str):
        return {"sha": "rest_sha_1", "message": "REST commit", "date": None}

    async def _rate_limited_tree(self, owner: str, repo: str, sha: str):
        raise GitHubRateLimitError("Rate limit exceeded on REST tree", status_code=429)

    def _dial_local_tls(self, pinned_ip: str, port: int) -> socket.socket:
        dialed_targets.append((pinned_ip, port))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(10.0)
        sock.connect(("127.0.0.1", tls_port))
        return sock

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo_trap)
    monkeypatch.setattr(GitHubClient, "get_repository_metadata", _mock_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", _mock_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", _rate_limited_tree)
    monkeypatch.setattr(GitService, "clone_and_iter_batches", _traced_clone_iter)
    monkeypatch.setattr(PinnedGitConnectProxy, "_dial_pinned_ip", _dial_local_tls)
    monkeypatch.setenv("GIT_SSL_CAINFO", str(cert_path))

    created_ids = []
    try:
        # 1. REST 429 falls back cleanly to real Git CLI over PinnedGitConnectProxy
        repo_ok_name = f"fallback-ok-{uuid.uuid4().hex[:6]}"
        resp_ok = await client.post(
            "/api/v1/repositories/connect",
            json={"url": f"https://github.com/p12-fb/{repo_ok_name}"},
        )
        assert resp_ok.status_code == 201, resp_ok.text
        repo_ok_id = uuid.UUID(resp_ok.json()["id"])
        created_ids.append(repo_ok_id)

        db_session.expire_all()
        repo_ok = (await db_session.execute(select(Repository).where(Repository.id == repo_ok_id))).scalar_one()
        assert repo_ok.status == "ready"
        assert dns_in_fallback == ["github.com"]
        assert dialed_targets and set(dialed_targets) == {("140.82.121.4", 443)}

        units = (
            await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo_ok_id))
        ).scalars().all()
        assert any(u.name == "verify_fallback_flow" for u in units)

        # 2. Fallback blocked on rebound IP or partial-batch GitCloneError cleans partial rows
        dialed_targets.clear()
        trap_active["rebind_all"] = True
        repo_fail = Repository(
            user_id=test_user.id,
            owner="p12-fb",
            name=f"fallback-fail-{uuid.uuid4().hex[:6]}",
            full_name=f"p12-fb/fallback-fail-{uuid.uuid4().hex[:6]}",
            url=f"https://github.com/p12-fb/fallback-fail-{uuid.uuid4().hex[:6]}",
            status="cloning",
        )
        db_session.add(repo_fail)
        await db_session.commit()
        created_ids.append(repo_fail.id)

        # Directly verify RepositoryService rollback removes pre-existing partial batch rows on GitCloneError
        db_session.add(
            RepositoryFile(
                repository_id=repo_fail.id,
                path="partial/temp.py",
                size_bytes=12,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content="x = 1\n",
            )
        )
        repo_fail.total_files = 1
        repo_fail.processed_files = 1
        await db_session.commit()

        await ingest_repository_task(
            repo_id=repo_fail.id,
            owner=repo_fail.owner,
            repo_name=repo_fail.name,
            default_branch="main",
            canonical_url=repo_fail.url,
            raw_token=None,
        )
        db_session.expire_all()
        await db_session.refresh(repo_fail)
        remaining_files = (
            await db_session.execute(
                select(RepositoryFile).where(RepositoryFile.repository_id == repo_fail.id)
            )
        ).scalars().all()
        assert repo_fail.status == "error"
        assert repo_fail.total_files == 0
        assert repo_fail.processed_files == 0
        assert remaining_files == []
        assert dialed_targets == [], "Blocked rebound IP must not open any proxy tunnel socket"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv_thread.join(timeout=2.0)
        for rid in created_ids:
            await db_session.execute(
                text("DELETE FROM repositories WHERE id = :rid"),
                {"rid": str(rid)},
            )
        if created_ids:
            await db_session.commit()


@pytest.mark.asyncio
async def test_phase12_git_fallback_non_gitclone_error_after_committed_batch_rollback(
    client, test_user, db_session, monkeypatch, tmp_path
):
    """
    Start an actual REST-to-Git fallback ingestion workflow with a multi-batch Git repository,
    confirm Batch 1 is actually committed to PostgreSQL, inject a non-GitCloneError during
    Batch 2 processing AND verify post-fallback processing failure, ensuring all partial
    RepositoryFile records are removed, counters and commit metadata are reset, status becomes
    'error', and unrelated repositories remain untouched.
    """
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import os
    import ssl
    import subprocess
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from sqlalchemy import select

    from app.core.config import verify_live_test_database_identity
    from app.github.client import GitHubRateLimitError
    from app.github.git_service import PinnedGitConnectProxy
    from app.services import repository_service as repo_svc_mod
    from app.services.code_intelligence_service import CodeIntelligenceService

    # Verify real isolated test PostgreSQL role privileges pass live inspection (and elevated SQL checks fail closed)
    sync_test_url = settings.test_database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    assert verify_live_test_database_identity(
        settings.test_database_url,
        sync_test_url,
        environment="testing",
    ) == ("repomind_test", "repomind_test_role")

    # Build a 2-file bare Git repository so ingestion_batch_size=1 produces 2 distinct committed batches
    work_repo = tmp_path / "work_batches"
    bare_repo = tmp_path / "bare_batches.git"
    (work_repo / "app").mkdir(parents=True)
    (work_repo / "app" / "batch_one.py").write_text("def first_fn():\n    return 1\n", encoding="utf-8")
    (work_repo / "app" / "batch_two.py").write_text("def second_fn():\n    return 2\n", encoding="utf-8")
    git_env = os.environ.copy()
    git_env.update(
        {
            "GIT_AUTHOR_NAME": "RepoMind QA",
            "GIT_AUTHOR_EMAIL": "qa@repomind.local",
            "GIT_COMMITTER_NAME": "RepoMind QA",
            "GIT_COMMITTER_EMAIL": "qa@repomind.local",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    subprocess.run(["git", "init"], cwd=work_repo, env=git_env, check=True, capture_output=True)
    subprocess.run(
        ["git", "add", "app/batch_one.py", "app/batch_two.py"],
        cwd=work_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-m", "two batch commit"],
        cwd=work_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "clone", "--bare", str(work_repo), str(bare_repo)],
        env=git_env,
        check=True,
        capture_output=True,
    )

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "github.com")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("github.com")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "batch_github_cert.pem"
    key_path = tmp_path / "batch_github_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )

    class _TwoBatchGitHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return None

        def _reply(self, status: int, content_type: str, payload: bytes):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if "service=git-upload-pack" in self.path:
                proc = subprocess.run(
                    ["git", "upload-pack", "--stateless-rpc", "--advertise-refs", str(bare_repo)],
                    capture_output=True,
                    check=True,
                )
                hdr = b"# service=git-upload-pack\n"
                pkt = f"{len(hdr) + 4:04x}".encode("ascii") + hdr + b"0000"
                self._reply(200, "application/x-git-upload-pack-advertisement", pkt + proc.stdout)
                return
            self._reply(404, "text/plain", b"not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            proc = subprocess.run(
                ["git", "upload-pack", "--stateless-rpc", str(bare_repo)],
                input=body,
                capture_output=True,
                check=True,
            )
            self._reply(200, "application/x-git-upload-pack-result", proc.stdout)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _TwoBatchGitHandler)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
    tls_port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    monkeypatch.setattr(settings, "ingestion_batch_size", 1)
    real_getaddrinfo = socket.getaddrinfo

    def _github_only_dns(host, port, *a, **kw):
        if host in ("github.com", "api.github.com", "www.github.com"):
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("140.82.121.4", int(port or 443)))]
        return real_getaddrinfo(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", _github_only_dns)
    monkeypatch.setattr(
        PinnedGitConnectProxy,
        "_dial_pinned_ip",
        lambda self, pinned_ip, port: (
            lambda s: (s.settimeout(10.0), s.connect(("127.0.0.1", tls_port)), s)[2]
        )(socket.socket(socket.AF_INET, socket.SOCK_STREAM)),
    )
    monkeypatch.setenv("GIT_SSL_CAINFO", str(cert_path))

    async def _mock_meta(self, owner: str, repo: str):
        return {
            "name": repo,
            "owner": owner,
            "full_name": f"{owner}/{repo}",
            "description": "Batch failure rollback QA",
            "url": f"https://github.com/{owner}/{repo}",
            "default_branch": "main",
            "is_private": False,
            "language": "Python",
            "stars_count": 1,
            "forks_count": 0,
            "open_issues_count": 0,
            "size_kb": 4,
        }

    async def _mock_commit(self, owner: str, repo: str, branch: str):
        return {"sha": "rest_sha_initial", "message": "REST commit", "date": None}

    async def _rate_limited_tree(self, owner: str, repo: str, sha: str):
        raise GitHubRateLimitError("Rate limited on tree", status_code=429)

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", _mock_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", _mock_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", _rate_limited_tree)

    # Seed unrelated healthy repository that must stay completely untouched
    unrelated_repo = Repository(
        user_id=test_user.id,
        owner="p12-unrelated",
        name=f"intact-{uuid.uuid4().hex[:6]}",
        full_name=f"p12-unrelated/intact-{uuid.uuid4().hex[:6]}",
        url=f"https://github.com/p12-unrelated/intact-{uuid.uuid4().hex[:6]}",
        status="ready",
        total_files=1,
        processed_files=1,
        last_commit_sha="unrelated_sha_999",
        last_commit_message="Keep intact",
    )
    db_session.add(unrelated_repo)
    await db_session.flush()
    db_session.add(
        RepositoryFile(
            repository_id=unrelated_repo.id,
            path="keep/intact.py",
            size_bytes=18,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content="KEEP = 'intact'\n",
        )
    )
    await db_session.commit()

    created_ids = [unrelated_repo.id]
    try:
        # Scenario A: Commit Batch 1 to PostgreSQL, then raise a non-GitCloneError on Batch 2
        orig_upsert = repo_svc_mod._upsert_file_batch
        batch_state = {"calls": 0, "committed_before_fail": 0}

        async def _fail_on_second_batch(session, repo_id_arg, existing_by_path, batch):
            batch_state["calls"] += 1
            if batch_state["calls"] == 1:
                return await orig_upsert(session, repo_id_arg, existing_by_path, batch)
            # Confirm Batch 1 is ALREADY committed in PostgreSQL using an independent session
            async with repo_svc_mod.AsyncSessionLocal() as probe_session:
                rows = (
                    await probe_session.execute(
                        select(RepositoryFile).where(RepositoryFile.repository_id == repo_id_arg)
                    )
                ).scalars().all()
                batch_state["committed_before_fail"] = len(rows)
            raise RuntimeError("Injected non-GitCloneError failure after Batch 1 commit")

        monkeypatch.setattr(repo_svc_mod, "_upsert_file_batch", _fail_on_second_batch)
        resp_mid = await client.post(
            "/api/v1/repositories/connect",
            json={"url": f"https://github.com/p12-fb/batch2-err-{uuid.uuid4().hex[:6]}"},
        )
        assert resp_mid.status_code == 201, resp_mid.text
        mid_id = uuid.UUID(resp_mid.json()["id"])
        created_ids.append(mid_id)

        assert batch_state["committed_before_fail"] == 1, "Batch 1 must have committed before failure"
        db_session.expire_all()
        mid_repo = (await db_session.execute(select(Repository).where(Repository.id == mid_id))).scalar_one()
        mid_files = (
            await db_session.execute(select(RepositoryFile).where(RepositoryFile.repository_id == mid_id))
        ).scalars().all()
        assert mid_repo.status == "error"
        assert "Injected non-GitCloneError failure after Batch 1 commit" in mid_repo.status_message
        assert mid_repo.total_files == 0
        assert mid_repo.processed_files == 0
        assert mid_repo.last_commit_sha is None
        assert mid_repo.last_commit_message is None
        assert mid_files == []

        # Scenario B: All fallback batches commit cleanly, then post-fallback parsing throws unexpected error
        monkeypatch.setattr(repo_svc_mod, "_upsert_file_batch", orig_upsert)

        async def _fail_analysis(*args, **kwargs):
            raise ValueError("Injected outer post-fallback analysis failure")

        monkeypatch.setattr(CodeIntelligenceService, "analyze_repository_files", staticmethod(_fail_analysis))
        resp_post = await client.post(
            "/api/v1/repositories/connect",
            json={"url": f"https://github.com/p12-fb/post-err-{uuid.uuid4().hex[:6]}"},
        )
        assert resp_post.status_code == 201, resp_post.text
        post_id = uuid.UUID(resp_post.json()["id"])
        created_ids.append(post_id)

        db_session.expire_all()
        post_repo = (await db_session.execute(select(Repository).where(Repository.id == post_id))).scalar_one()
        post_files = (
            await db_session.execute(select(RepositoryFile).where(RepositoryFile.repository_id == post_id))
        ).scalars().all()
        assert post_repo.status == "error"
        assert "Injected outer post-fallback analysis failure" in post_repo.status_message
        assert post_repo.total_files == 0
        assert post_repo.processed_files == 0
        assert post_repo.last_commit_sha is None
        assert post_repo.last_commit_message is None
        assert post_files == []

        # Verify unrelated repository and its files are completely untouched
        await db_session.refresh(unrelated_repo)
        unrelated_files = (
            await db_session.execute(
                select(RepositoryFile).where(RepositoryFile.repository_id == unrelated_repo.id)
            )
        ).scalars().all()
        assert unrelated_repo.status == "ready"
        assert unrelated_repo.total_files == 1
        assert unrelated_repo.processed_files == 1
        assert unrelated_repo.last_commit_sha == "unrelated_sha_999"
        assert unrelated_repo.last_commit_message == "Keep intact"
        assert len(unrelated_files) == 1 and unrelated_files[0].path == "keep/intact.py"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv_thread.join(timeout=2.0)
        for rid in created_ids:
            await db_session.execute(
                text("DELETE FROM repositories WHERE id = :rid"),
                {"rid": str(rid)},
            )
        if created_ids:
            await db_session.commit()

