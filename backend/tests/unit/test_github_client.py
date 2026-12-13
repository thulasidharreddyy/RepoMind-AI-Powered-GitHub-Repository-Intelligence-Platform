"""
RepoMind Unit Tests – GitHub REST Client (Trees, Rate Limits, Blobs)
=====================================================================
Uses httpx.MockTransport for 100% deterministic, offline verification of:
  - Complete recursive tree retrieval
  - Truncated recursive tree detection + subtree BFS fallback (skipping ignored dirs)
  - Failure reporting when complete tree retrieval cannot be achieved
  - Rate-limit 429 & 403 handling honoring Retry-After / bounded exponential backoff
  - Immediate fail-fast on permanent 401/403-auth errors without retrying
  - Blob retrieval for text, empty files, null-byte binary detection, and oversized guards
"""

import base64
import time
import httpx
import pytest

from app.core.config import settings
from app.github.client import (
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubClient,
    GitHubRateLimitError,
    GitHubTreeIncompleteError,
)

pytestmark = pytest.mark.unit


def _make_mock_client(handler, token=None) -> GitHubClient:
    """Create a GitHubClient wired to an in-memory httpx.MockTransport."""
    gh = GitHubClient(token=token)
    gh.client = httpx.AsyncClient(
        base_url=GitHubClient.BASE_URL,
        transport=httpx.MockTransport(handler),
        headers=gh.client.headers,
        follow_redirects=True,
        event_hooks={"response": [gh._validate_redirect]},
    )
    return gh


@pytest.mark.asyncio
async def test_complete_recursive_tree():
    """Verify standard non-truncated recursive tree uses 1 request and returns complete=True."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "sha": "commit123",
                "truncated": False,
                "tree": [
                    {"path": "src", "type": "tree", "sha": "dir1"},
                    {"path": "src/main.py", "type": "blob", "sha": "b1", "size": 120},
                    {"path": "README.md", "type": "blob", "sha": "b2", "size": 45},
                ],
            },
        )

    async with _make_mock_client(handler) as gh:
        res = await gh.get_git_tree("owner", "repo", "commit123")

    assert res.complete is True
    assert res.truncated is False
    assert res.mode == "recursive"
    assert len(res.files) == 2
    assert [f["path"] for f in res.files] == ["src/main.py", "README.md"]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_truncated_tree_falls_back_to_subtree_traversal():
    """Verify truncated recursive tree triggers subtree BFS while skipping ignored dirs and preserving paths."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "recursive=1" in url:
            return httpx.Response(200, json={"sha": "root_sha", "truncated": True, "tree": []})
        if url.endswith("/git/trees/root_sha"):
            return httpx.Response(
                200,
                json={
                    "sha": "root_sha",
                    "truncated": False,
                    "tree": [
                        {"path": "src", "type": "tree", "sha": "src_sha"},
                        {"path": "node_modules", "type": "tree", "sha": "nm_sha"},
                        {"path": "main.py", "type": "blob", "sha": "b_main", "size": 50},
                    ],
                },
            )
        if url.endswith("/git/trees/src_sha"):
            return httpx.Response(
                200,
                json={
                    "sha": "src_sha",
                    "truncated": False,
                    "tree": [
                        {"path": "app.py", "type": "blob", "sha": "b_app", "size": 80},
                    ],
                },
            )
        pytest.fail(f"Unexpected tree request (ignored dir should not be fetched): {url}")

    async with _make_mock_client(handler) as gh:
        res = await gh.get_git_tree("owner", "repo", "root_sha")

    assert res.complete is True
    assert res.mode == "subtree_traversal"
    assert sorted(f["path"] for f in res.files) == ["main.py", "src/app.py"]
    # recursive(1) + root(1) + src(1) == 3 calls; node_modules skipped completely
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_incomplete_tree_raises_error_when_subtree_fails(monkeypatch):
    """Verify GitHubTreeIncompleteError is raised if subtree traversal cannot finish completely."""
    monkeypatch.setattr(settings, "github_max_tree_requests", 2)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "recursive=1" in url:
            return httpx.Response(200, json={"truncated": True, "tree": []})
        # Subtree itself truncated -> cannot complete
        return httpx.Response(200, json={"truncated": True, "tree": [{"path": "x", "type": "blob"}]})

    async with _make_mock_client(handler) as gh:
        with pytest.raises(GitHubTreeIncompleteError, match="truncated"):
            await gh.get_git_tree("owner", "repo", "root_sha")


@pytest.mark.asyncio
async def test_rate_limit_429_respects_retry_after_and_succeeds(monkeypatch):
    """Verify HTTP 429 with Retry-After retries boundedly and succeeds when rate limit clears."""
    monkeypatch.setattr(settings, "github_max_retries", 3)
    monkeypatch.setattr(settings, "github_retry_min_wait", 0.01)
    monkeypatch.setattr(settings, "github_retry_max_wait", 1.0)

    attempts = 0
    sleep_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    import asyncio
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0.25", "X-RateLimit-Remaining": "0"},
                json={"message": "API rate limit exceeded"},
            )
        return httpx.Response(200, json={"name": "Hello-World", "owner": {"login": "octocat"}, "full_name": "octocat/Hello-World"})

    async with _make_mock_client(handler) as gh:
        meta = await gh.get_repository_metadata("octocat", "Hello-World")

    assert meta["full_name"] == "octocat/Hello-World"
    assert attempts == 2
    assert sleep_calls == [0.25]


@pytest.mark.asyncio
async def test_rate_limit_exhaustion_raises_bounded_error(monkeypatch):
    """Verify continuous HTTP 403 rate limits abort cleanly after bounded max retries."""
    monkeypatch.setattr(settings, "github_max_retries", 3)
    monkeypatch.setattr(settings, "github_retry_min_wait", 0.01)
    monkeypatch.setattr(settings, "github_retry_max_wait", 1.0)

    sleep_calls = []
    import asyncio

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 1)},
            json={"message": "API rate limit exceeded"},
        )

    async with _make_mock_client(handler) as gh:
        with pytest.raises(GitHubRateLimitError):
            await gh.get_repository_metadata("octocat", "Hello-World")

    assert attempts == 3


@pytest.mark.asyncio
async def test_unbounded_retry_after_fails_fast(monkeypatch):
    """Verify excessively long Retry-After (> max_wait) raises GitHubRateLimitError without stalling."""
    monkeypatch.setattr(settings, "github_max_retries", 3)
    monkeypatch.setattr(settings, "github_retry_max_wait", 5.0)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "3600"}, json={"message": "Wait 1 hour"})

    async with _make_mock_client(handler) as gh:
        with pytest.raises(GitHubRateLimitError, match="exceeds configured max wait"):
            await gh.get_repository_metadata("octocat", "Hello-World")

    assert calls == 1


@pytest.mark.asyncio
async def test_permanent_auth_errors_never_retried(monkeypatch):
    """Verify HTTP 401 and non-rate-limit HTTP 403 fail immediately on attempt 1 with zero retries."""
    monkeypatch.setattr(settings, "github_max_retries", 3)
    calls = 0

    def handler_401(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"message": "Bad credentials"})

    async with _make_mock_client(handler_401, token="ghp_expired_123456") as gh:
        with pytest.raises(GitHubAuthenticationError, match="Invalid or expired"):
            await gh.get_repository_metadata("private", "repo")
    assert calls == 1

    calls = 0

    def handler_403_auth(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "4900"}, json={"message": "Resource not accessible by integration"})

    async with _make_mock_client(handler_403_auth, token="ghp_noscope_123456") as gh:
        with pytest.raises(GitHubAuthenticationError, match="authorization denied"):
            await gh.get_repository_metadata("private", "repo")
    assert calls == 1


@pytest.mark.asyncio
async def test_blob_content_retrieval_variants():
    """Verify base64 decoding, empty file handling, null-byte binary detection, and oversized skip."""
    encoded_src = base64.b64encode("def hello():\n    return 'world'\n".encode()).decode()
    encoded_bin = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/blobs/sha_src"):
            return httpx.Response(200, json={"size": 30, "encoding": "base64", "content": encoded_src})
        if url.endswith("/blobs/sha_empty"):
            return httpx.Response(200, json={"size": 0, "encoding": "base64", "content": ""})
        if url.endswith("/blobs/sha_bin"):
            return httpx.Response(200, json={"size": 10, "encoding": "base64", "content": encoded_bin})
        if url.endswith("/blobs/sha_huge"):
            return httpx.Response(200, json={"size": 600 * 1024, "encoding": "base64", "content": encoded_src})
        return httpx.Response(200, json={"size": 100, "encoding": "none", "content": ""})

    async with _make_mock_client(handler) as gh:
        text, is_bin = await gh.get_blob_content("o", "r", "sha_src")
        assert is_bin is False
        assert "def hello()" in text

        empty_text, empty_bin = await gh.get_blob_content("o", "r", "sha_empty")
        assert empty_bin is False
        assert empty_text == ""

        bin_text, detected_bin = await gh.get_blob_content("o", "r", "sha_bin")
        assert detected_bin is True
        assert bin_text is None

        huge_text, huge_bin = await gh.get_blob_content("o", "r", "sha_huge")
        assert huge_text is None and huge_bin is False

        with pytest.raises(GitHubAPIError, match="Unsupported GitHub blob encoding"):
            await gh.get_blob_content("o", "r", "sha_badenc")
