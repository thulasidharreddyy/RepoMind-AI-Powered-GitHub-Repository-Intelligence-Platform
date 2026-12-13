"""
RepoMind Integration Tests – Repositories & End-to-End Ingestion + Phase 3
============================================================================
Reproducible PostgreSQL integration tests (isolated `repomind_test` database)
with deterministic mocked GitHub REST API and Git shallow-clone fallback.
Never hits live GitHub DNS or production/dev databases.
"""

import os
import tempfile
from urllib.parse import quote
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.github.client import (
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubClient,
    GitHubRateLimitError,
    GitHubResourceNotFoundError,
    GitTreeResult,
)
from app.github.git_service import GitService
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile

pytestmark = pytest.mark.integration

PYTHON_FIXTURE = (
    '"""Sample module docstring."""\n'
    "import json\n"
    "\n"
    "def py_one(x):\n"
    "    return x + 1\n"
    "\n"
    "def py_two(x):\n"
    "    return x * 2\n"
    "\n"
    "def py_three(x):\n"
    "    return x - 1\n"
)

JS_FIXTURE = (
    "import { cfg } from './cfg';\n"
    "function jsOne(a) { return a; }\n"
    "function jsTwo(b) { return b + 1; }\n"
    "const jsThree = (c) => c * 3;\n"
)


@pytest.mark.asyncio
async def test_connect_invalid_url_rejected(client):
    """Verify SSRF URL rejections return HTTP 400."""
    for bad_url in (
        "http://github.com/owner/repo",
        "https://gitlab.com/owner/repo",
        "https://github.com/owner/../repo",
    ):
        resp = await client.post("/api/v1/repositories/connect", json={"url": bad_url})
        assert resp.status_code == 400
        assert "Security validation failed" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_rest_ingestion_stores_content_and_parses_code_units(client, db_session, monkeypatch):
    """
    Prove that REST ingestion:
      1. Calls get_blob_content() for eligible source files and stores content + hash.
      2. Skips ignored directories, binary assets, and >500 KB oversized files.
      3. Runs Phase 3 Tree-sitter parsing and persists CodeUnits (>=3 Python & >=3 JS functions).
      4. Exposes code units & analysis summary via REST endpoints cleanly.
    """
    blobs = {
        "sha_py": (PYTHON_FIXTURE, False),
        "sha_js": (JS_FIXTURE, False),
        "sha_empty": ("", False),
        "sha_special": ("# Hello special chars\n", False),
    }
    fetched_blob_shas = []

    async def fake_meta(self, owner, repo):
        return {
            "name": repo,
            "owner": owner,
            "full_name": f"{owner}/{repo}",
            "description": "Mocked test repo",
            "url": f"https://github.com/{owner}/{repo}",
            "default_branch": "main",
            "is_private": False,
            "language": "Python",
            "stars_count": 10,
            "forks_count": 2,
            "open_issues_count": 0,
            "size_kb": 50,
        }

    async def fake_commit(self, owner, repo, branch):
        return {"sha": "abc123def", "message": "Initial commit", "date": "2026-11-25T00:00:00Z"}

    async def fake_tree(self, owner, repo, commit_sha):
        return GitTreeResult(
            files=[
                {"path": "app/core.py", "size": len(PYTHON_FIXTURE), "sha": "sha_py", "type": "blob"},
                {"path": "web/index.js", "size": len(JS_FIXTURE), "sha": "sha_js", "type": "blob"},
                {"path": "app/__init__.py", "size": 0, "sha": "sha_empty", "type": "blob"},
                {"path": "docs/Guide #1 [v2].md", "size": 22, "sha": "sha_special", "type": "blob"},
                {"path": "node_modules/pkg/ignored.js", "size": 40, "sha": "sha_ign", "type": "blob"},
                {"path": "assets/logo.png", "size": 2048, "sha": "sha_bin", "type": "blob"},
                {"path": "app/huge.py", "size": 600 * 1024, "sha": "sha_huge", "type": "blob"},
            ],
            complete=True,
            truncated=False,
            mode="recursive",
        )

    async def fake_blob(self, owner, repo, file_sha):
        fetched_blob_shas.append(file_sha)
        return blobs[file_sha]

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", fake_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", fake_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", fake_tree)
    monkeypatch.setattr(GitHubClient, "get_blob_content", fake_blob)

    resp = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/phase3-org/rest-full-repo"},
    )
    assert resp.status_code == 201
    repo_id = resp.json()["id"]

    try:
        # Blob fetch should have been skipped for node_modules, .png, and huge.py
        assert set(fetched_blob_shas) == {"sha_py", "sha_js", "sha_empty", "sha_special"}

        status_resp = await client.get(f"/api/v1/repositories/{repo_id}/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["status"] == "ready"

        # Verify stored content & special-character file URL encoding
        encoded_special = "/".join(quote(s, safe="") for s in "docs/Guide #1 [v2].md".split("/"))
        file_resp = await client.get(f"/api/v1/repositories/{repo_id}/files/{encoded_special}")
        assert file_resp.status_code == 200
        assert file_resp.json()["content"] == "# Hello special chars\n"

        # Verify empty file stored cleanly
        empty_resp = await client.get(f"/api/v1/repositories/{repo_id}/files/app/__init__.py")
        assert empty_resp.status_code == 200
        assert empty_resp.json()["content"] == ""

        # Verify Phase 3 CodeUnits in PostgreSQL via API & ORM
        units_resp = await client.get(f"/api/v1/repositories/{repo_id}/code-units")
        assert units_resp.status_code == 200
        items = units_resp.json()["items"]

        py_funcs = [u for u in items if u["language"] == "python" and u["unit_type"] == "function"]
        js_funcs = [u for u in items if u["language"] == "javascript" and u["unit_type"] == "function"]
        assert len(py_funcs) >= 3
        assert len(js_funcs) >= 3
        assert [f["name"] for f in py_funcs] == ["py_one", "py_two", "py_three"]
        assert py_funcs[0]["file_path"] == "app/core.py"
        assert py_funcs[0]["start_line"] == 4 and py_funcs[0]["end_line"] == 5
        assert "return x + 1" in py_funcs[0]["source_text"]
        assert len(py_funcs[0]["file_hash"]) == 64

        # Verify ignored & oversized files did NOT produce any code units
        assert not any(u["file_path"] in ("node_modules/pkg/ignored.js", "app/huge.py", "assets/logo.png") for u in items)

        summary_resp = await client.get(f"/api/v1/repositories/{repo_id}/analysis")
        assert summary_resp.status_code == 200
        summary = summary_resp.json()
        assert summary["parsed_files"] == 3  # core.py, index.js, __init__.py
        assert summary["skipped_files"] == 4  # md, node_modules, png, huge.py
    finally:
        del_resp = await client.delete(f"/api/v1/repositories/{repo_id}")
        assert del_resp.status_code == 204
        # Cascade verification: no orphaned files or code units remain
        remaining_units = await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo_id))
        assert remaining_units.scalars().all() == []


@pytest.mark.asyncio
async def test_failed_blob_retrieval_reports_error(client, monkeypatch):
    """Verify failed source-content blob retrieval is NOT silently ignored as 'ready'."""
    async def fake_meta(self, owner, repo):
        return {
            "name": repo, "owner": owner, "full_name": f"{owner}/{repo}",
            "url": f"https://github.com/{owner}/{repo}", "default_branch": "main",
            "is_private": False, "language": "Python", "stars_count": 0,
            "forks_count": 0, "open_issues_count": 0, "size_kb": 1,
        }

    async def fake_commit(self, owner, repo, branch):
        return {"sha": "sha_top", "message": "init"}

    async def fake_tree(self, owner, repo, sha):
        return GitTreeResult(
            files=[{"path": "broken_blob.py", "size": 50, "sha": "missing_sha", "type": "blob"}],
            complete=True, truncated=False, mode="recursive",
        )

    async def fake_blob(self, owner, repo, file_sha):
        raise GitHubAPIError("Blob missing on remote storage", status_code=500)

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", fake_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", fake_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", fake_tree)
    monkeypatch.setattr(GitHubClient, "get_blob_content", fake_blob)

    resp = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/phase3-org/blob-error-repo"},
    )
    assert resp.status_code == 201
    repo_id = resp.json()["id"]

    try:
        st = (await client.get(f"/api/v1/repositories/{repo_id}/status")).json()
        assert st["status"] == "error"
        assert "failed to retrieve source content" in st["status_message"].lower()
        assert "broken_blob.py" in st["status_message"]
    finally:
        await client.delete(f"/api/v1/repositories/{repo_id}")


@pytest.mark.asyncio
async def test_git_fallback_ingestion_and_parsing(client, monkeypatch):
    """Verify unauthenticated rate-limit triggers bounded Git fallback and feeds Phase 3 parser cleanly."""
    async def rate_limited_meta(self, owner, repo):
        raise GitHubRateLimitError("Rate limit hit", status_code=429)

    async def rate_limited_commit(self, owner, repo, branch):
        raise GitHubRateLimitError("Rate limit hit", status_code=429)

    def fake_batches(cls, canonical_url, owner, repo_name, token=None, batch_size=None):
        yield {
            "type": "metadata",
            "default_branch": "main",
            "commit_sha": "deadbeef123",
            "commit_message": "Fallback clone commit",
        }
        yield {
            "type": "batch",
            "files": [
                {
                    "path": "src/main.py",
                    "size_bytes": len(PYTHON_FIXTURE),
                    "extension": ".py",
                    "is_binary": False,
                    "is_ignored": False,
                    "content": PYTHON_FIXTURE,
                },
                {
                    "path": "src/app.js",
                    "size_bytes": len(JS_FIXTURE),
                    "extension": ".js",
                    "is_binary": False,
                    "is_ignored": False,
                    "content": JS_FIXTURE,
                },
            ],
            "truncated": False,
        }

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", rate_limited_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", rate_limited_commit)
    monkeypatch.setattr(GitService, "clone_and_iter_batches", classmethod(fake_batches))

    resp = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/phase3-org/git-fallback-repo"},
    )
    assert resp.status_code == 201
    repo_id = resp.json()["id"]

    try:
        st = (await client.get(f"/api/v1/repositories/{repo_id}/status")).json()
        assert st["status"] == "ready"
        units = (await client.get(f"/api/v1/repositories/{repo_id}/code-units")).json()["items"]
        assert len([u for u in units if u["language"] == "python" and u["unit_type"] == "function"]) == 3
        assert len([u for u in units if u["language"] == "javascript" and u["unit_type"] == "function"]) == 3
    finally:
        await client.delete(f"/api/v1/repositories/{repo_id}")


@pytest.mark.asyncio
async def test_private_repo_authorization_and_token_errors(client, monkeypatch):
    """Verify private repo 404, invalid token 401 (no fallback), and valid token masking/encryption."""
    async def mock_404(self, owner, repo):
        raise GitHubResourceNotFoundError("Not found", status_code=404)

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", mock_404)
    r404 = await client.post("/api/v1/repositories/connect", json={"url": "https://github.com/priv-org/secret"})
    assert r404.status_code == 404
    assert "provide an authorized token" in r404.json()["detail"].lower()

    async def mock_401(self, owner, repo):
        raise GitHubAuthenticationError("Invalid or expired GitHub access token.", status_code=401)

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", mock_401)
    r401 = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/priv-org/secret", "token": "ghp_invalid_token_123456"},
    )
    assert r401.status_code == 401

    # Valid private token path
    async def mock_priv_ok(self, owner, repo):
        return {
            "name": repo, "owner": owner, "full_name": f"{owner}/{repo}",
            "url": f"https://github.com/{owner}/{repo}", "default_branch": "main",
            "is_private": True, "language": "Python", "stars_count": 0,
            "forks_count": 0, "open_issues_count": 0, "size_kb": 10,
        }

    async def mock_commit(self, owner, repo, branch):
        return {"sha": "priv123", "message": "private commit"}

    async def mock_tree(self, owner, repo, sha):
        return GitTreeResult(files=[], complete=True, truncated=False, mode="recursive")

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", mock_priv_ok)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", mock_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", mock_tree)

    secret_token = "ghp_valid_private_secret_998877"
    r_ok = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/priv-org/secret-ok", "token": secret_token},
    )
    assert r_ok.status_code == 201
    repo_id = r_ok.json()["id"]
    try:
        assert r_ok.json()["is_private"] is True
        assert r_ok.json()["has_token"] is True
        assert r_ok.json()["masked_token"] == "ghp_****8877"
        assert secret_token not in r_ok.text
    finally:
        await client.delete(f"/api/v1/repositories/{repo_id}")


@pytest.mark.asyncio
async def test_large_repository_file_count_cap(client, monkeypatch):
    """Verify repositories exceeding MAX_REPO_FILES are bounded safely and report cap notice."""
    monkeypatch.setattr(settings, "max_repo_files", 3)

    async def fake_meta(self, owner, repo):
        return {
            "name": repo, "owner": owner, "full_name": f"{owner}/{repo}",
            "url": f"https://github.com/{owner}/{repo}", "default_branch": "main",
            "is_private": False, "language": "Python", "stars_count": 0,
            "forks_count": 0, "open_issues_count": 0, "size_kb": 100,
        }

    async def fake_commit(self, owner, repo, branch):
        return {"sha": "capsha", "message": "large repo"}

    async def fake_tree(self, owner, repo, sha):
        return GitTreeResult(
            files=[
                {"path": f"mod/f_{i}.py", "size": 20, "sha": f"sha_{i}", "type": "blob"}
                for i in range(6)
            ],
            complete=True, truncated=False, mode="recursive",
        )

    async def fake_blob(self, owner, repo, sha):
        return (f"def fn_{sha}(): return 1\n", False)

    monkeypatch.setattr(GitHubClient, "get_repository_metadata", fake_meta)
    monkeypatch.setattr(GitHubClient, "get_latest_commit", fake_commit)
    monkeypatch.setattr(GitHubClient, "get_git_tree", fake_tree)
    monkeypatch.setattr(GitHubClient, "get_blob_content", fake_blob)

    resp = await client.post(
        "/api/v1/repositories/connect",
        json={"url": "https://github.com/phase3-org/large-capped-repo"},
    )
    assert resp.status_code == 201
    repo_id = resp.json()["id"]
    try:
        st = (await client.get(f"/api/v1/repositories/{repo_id}/status")).json()
        assert st["status"] == "ready"
        assert st["total_files"] == 3
        assert "capped at 3 files" in st["status_message"]
    finally:
        await client.delete(f"/api/v1/repositories/{repo_id}")
