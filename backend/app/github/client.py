"""
RepoMind GitHub Integration – Async API Client
===============================================
Communicates with the GitHub REST API v3 using httpx with:
  - Centralized SSRF-safe redirect validation on all 3xx responses.
  - Bounded rate-limit retries honoring Retry-After and X-RateLimit-Reset headers
    plus exponential backoff for transient network/429 errors.
  - Immediate fail-fast (no retries) on permanent 400/401/403-auth/404 errors.
  - Truncated recursive tree detection with non-recursive subtree BFS traversal
    and explicit incomplete-tree failure reporting.
  - Base64 blob decoding with binary/null-byte and oversized blob guards.
"""

import asyncio
import base64
import contextvars
import ipaddress
import ssl
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple, Union
import httpcore
import httpx

from app.code_analysis.file_filter import (
    BINARY_EXTENSIONS,
    IGNORED_DIR_NAMES,
    is_binary_extension,
    is_file_ignored,
)
from app.core.config import settings
from app.core.logging import get_logger
from app.security.url_validator import (
    ALLOWED_REDIRECT_HOSTS,
    URLValidationError,
    is_ip_blocked,
    resolve_and_verify_host,
    validate_outbound_url_and_resolve,
    validate_outbound_url_structure,
    validate_redirect_url,
    validate_redirect_url_and_resolve,
)

logger = get_logger(__name__)


class GitHubAPIError(Exception):
    """Base exception for GitHub API failures."""
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class GitHubSSRFError(GitHubAPIError):
    """Raised when an outbound redirect or URL violates SSRF protections."""
    pass


class GitHubAuthenticationError(GitHubAPIError):
    """Raised on invalid/expired credentials (401) or non-rate-limit 403 authorization failures."""
    pass


class GitHubRateLimitError(GitHubAPIError):
    """Raised when GitHub API rate limit is exceeded or retry budget is exhausted."""
    def __init__(
        self,
        message: str,
        status_code: Optional[int] = 429,
        retry_after: Optional[float] = None,
        reset_at: Optional[int] = None,
    ):
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after
        self.reset_at = reset_at


class GitHubResourceNotFoundError(GitHubAPIError):
    """Raised when repository or resource does not exist or requires authentication."""
    pass


class GitHubTreeIncompleteError(GitHubAPIError):
    """Raised when repository tree retrieval is truncated and cannot be completed safely."""
    pass


@dataclass
class GitTreeResult:
    """Structured result from repository git tree retrieval."""
    files: List[Dict[str, Any]]
    complete: bool
    truncated: bool
    mode: str  # "recursive" | "subtree_traversal"


_PINNED_DNS_CONTEXT: contextvars.ContextVar[
    Optional[Dict[Tuple[str, int], Tuple[str, ...]]]
] = contextvars.ContextVar("github_pinned_dns", default=None)

MAX_GITHUB_REDIRECTS = 5


def _resolve_verified_pin(hostname: str, port: int) -> Tuple[str, ...]:
    """
    Validate host/port allowlist and return SSRF-verified IP addresses.
    Reuses the active per-hop pinned resolution without issuing a second DNS lookup.
    """
    norm_host = (hostname or "").strip().lower()
    target_port = int(port)
    if target_port != 443:
        raise URLValidationError("SSRF blocked: Outbound connections are restricted to port 443.")
    if not norm_host or norm_host not in ALLOWED_REDIRECT_HOSTS:
        raise URLValidationError(
            f"SSRF blocked: Outbound connection to unauthorized host '{norm_host}' prohibited."
        )

    pinned_map = _PINNED_DNS_CONTEXT.get()
    if pinned_map is not None and (norm_host, target_port) in pinned_map:
        pinned_ips = pinned_map[(norm_host, target_port)]
        if not pinned_ips:
            raise URLValidationError(f"Could not resolve host '{norm_host}'.")
        verified = []
        for ip_str in pinned_ips:
            if is_ip_blocked(ip_str):
                raise URLValidationError(
                    f"Resolved IP '{ip_str}' for host '{norm_host}' is in a restricted network range."
                )
            verified.append(ipaddress.ip_address(ip_str).compressed)
        return tuple(verified)

    return resolve_and_verify_host(norm_host, target_port)


class SSRFBoundNetworkBackend(httpcore.AsyncNetworkBackend):
    """
    httpcore network backend enforcing DNS-to-connection IP pinning.

    Connects strictly to IP literals validated in `url_validator` (bypassing any second
    DNS lookup during TCP connect), rejects unauthorized hosts/ports/Unix sockets, and
    preserves `httpcore`'s original `self._origin.host` for TLS SNI, X.509 hostname
    verification, and the HTTP Host header.
    """

    def __init__(self, inner_backend: Optional[httpcore.AsyncNetworkBackend] = None) -> None:
        self._inner = inner_backend or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Optional[Iterable[Any]] = None,
    ) -> httpcore.AsyncNetworkStream:
        norm_host = (host or "").strip().lower()
        target_port = int(port)
        try:
            verified_ips = _resolve_verified_pin(norm_host, target_port)
        except URLValidationError as exc:
            raise GitHubSSRFError(str(exc), status_code=400) from exc

        last_exc: Optional[Exception] = None
        for ip_str in verified_ips:
            if is_ip_blocked(ip_str):
                raise GitHubSSRFError(
                    f"Resolved IP '{ip_str}' for host '{norm_host}' is in a restricted network range.",
                    status_code=400,
                )
            pinned_ip = ipaddress.ip_address(ip_str).compressed
            try:
                return await self._inner.connect_tcp(
                    host=pinned_ip,
                    port=target_port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc
                continue

        if last_exc is not None:
            raise last_exc
        raise httpcore.ConnectError(f"Failed to connect to validated endpoints for '{norm_host}'.")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: Optional[float] = None,
        socket_options: Optional[Iterable[Any]] = None,
    ) -> httpcore.AsyncNetworkStream:
        raise GitHubSSRFError("SSRF blocked: Unix domain socket connections are prohibited.", status_code=400)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class SSRFPinnedHTTPTransport(httpx.AsyncHTTPTransport):
    """
    HTTPX AsyncHTTPTransport wired to `SSRFBoundNetworkBackend`.
    Disables environment proxy inheritance (`trust_env=False`), enforces TLS verification,
    and pins each request hop's resolved public IPs before socket connection.
    """

    def __init__(
        self,
        *,
        verify: Union[ssl.SSLContext, str, bool] = True,
        cert: Any = None,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits = httpx.Limits(
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
        ),
        retries: int = 0,
        socket_options: Optional[Iterable[Any]] = None,
        network_backend: Optional[httpcore.AsyncNetworkBackend] = None,
        inner_network_backend: Optional[httpcore.AsyncNetworkBackend] = None,
    ) -> None:
        if verify is False:
            raise ValueError("TLS certificate verification cannot be disabled on SSRFPinnedHTTPTransport.")
        ssl_context = httpx.create_ssl_context(verify=verify, cert=cert, trust_env=False)
        self._network_backend = network_backend or SSRFBoundNetworkBackend(
            inner_backend=inner_network_backend
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            socket_options=socket_options,
            network_backend=self._network_backend,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            _, host, port = validate_outbound_url_structure(str(request.url))
        except URLValidationError as exc:
            raise GitHubSSRFError(str(exc), status_code=400) from exc

        existing = _PINNED_DNS_CONTEXT.get()
        if existing is not None and (host, port) in existing:
            return await super().handle_async_request(request)

        try:
            verified_ips = resolve_and_verify_host(host, port)
        except URLValidationError as exc:
            raise GitHubSSRFError(str(exc), status_code=400) from exc

        token = _PINNED_DNS_CONTEXT.set({(host, port): verified_ips})
        try:
            return await super().handle_async_request(request)
        finally:
            _PINNED_DNS_CONTEXT.reset(token)


class GitHubClient:
    """
    Async client for GitHub REST API interactions.
    """

    BASE_URL = "https://api.github.com"

    @staticmethod
    async def _validate_redirect(response: httpx.Response) -> None:
        """Inspect and validate 3xx redirects through centralized SSRF validator."""
        if response.is_redirect:
            location = response.headers.get("Location")
            if not location:
                raise GitHubSSRFError(
                    "SSRF blocked: Redirect response missing Location header.",
                    status_code=400,
                )
            base_url = str(response.request.url) if response.request else GitHubClient.BASE_URL
            try:
                validate_redirect_url(location, base_url=base_url)
            except URLValidationError as exc:
                raise GitHubSSRFError(str(exc), status_code=400) from exc

    def __init__(
        self,
        token: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.token = token.strip() if token else None
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "RepoMind-Assistant/0.1.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        self._transport = transport or SSRFPinnedHTTPTransport(verify=True)
        self.client = httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers=headers,
            timeout=float(settings.github_api_timeout),
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    async def close(self):
        """Close the underlying HTTP client session."""
        await self.client.aclose()

    def _extract_rate_limits(self, response: httpx.Response) -> Dict[str, Any]:
        """Extract rate limit headers for observability and bounded retry calculations."""
        remaining = response.headers.get("x-ratelimit-remaining")
        limit = response.headers.get("x-ratelimit-limit")
        reset_time = response.headers.get("x-ratelimit-reset")
        retry_after = response.headers.get("retry-after")

        def _parse_int(val: Optional[str]) -> Optional[int]:
            if val is None:
                return None
            try:
                return int(val.strip())
            except ValueError:
                return None

        def _parse_float(val: Optional[str]) -> Optional[float]:
            if val is None:
                return None
            try:
                return max(0.0, float(val.strip()))
            except ValueError:
                return None

        return {
            "limit": _parse_int(limit),
            "remaining": _parse_int(remaining),
            "reset": _parse_int(reset_time),
            "retry_after": _parse_float(retry_after),
        }

    @staticmethod
    def _extract_error_message(response: httpx.Response, default: str) -> str:
        """Safely parse JSON error message without crashing on non-JSON responses."""
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("message"):
                return str(payload["message"])
        except Exception:
            pass
        return response.text[:300] if response.text else default

    def _compute_retry_wait(self, attempt: int, rate_info: Dict[str, Any]) -> Tuple[Optional[float], Optional[str]]:
        """
        Compute bounded wait seconds for rate-limited responses.
        Returns (wait_seconds, reason_if_unbounded).
        If Retry-After / X-RateLimit-Reset demands longer than github_retry_max_wait,
        fail fast rather than stalling workers or making futile immediate retries.
        """
        max_wait = float(settings.github_retry_max_wait)
        min_wait = float(settings.github_retry_min_wait)

        retry_after = rate_info.get("retry_after")
        if retry_after is not None:
            if retry_after > max_wait:
                return None, f"Retry-After ({retry_after:.1f}s) exceeds configured max wait ({max_wait:.1f}s)."
            return max(retry_after, 0.0), None

        reset_ts = rate_info.get("reset")
        if reset_ts is not None:
            delta = max(0.0, float(reset_ts) - time.time())
            if delta > max_wait:
                return None, f"Rate-limit reset ({delta:.1f}s away) exceeds configured max wait ({max_wait:.1f}s)."
            return min(delta, max_wait), None

        exp_wait = min(max_wait, min_wait * (2 ** attempt))
        return exp_wait, None

    async def _send_with_ssrf_redirects(
        self, method: str, path: str, **kwargs
    ) -> httpx.Response:
        """
        Execute an outbound request with manual redirect handling where every hop
        performs single-lookup DNS resolution, strict SSRF verification, and
        IP connection pinning without trusting automatic HTTPX redirects.
        """
        request = self.client.build_request(method, path, **kwargs)
        try:
            current_url, current_host, current_port, pinned_ips = validate_outbound_url_and_resolve(
                str(request.url)
            )
        except URLValidationError as exc:
            raise GitHubSSRFError(str(exc), status_code=400) from exc

        for hop in range(MAX_GITHUB_REDIRECTS + 1):
            token = _PINNED_DNS_CONTEXT.set({(current_host, current_port): pinned_ips})
            try:
                response = await self.client.send(request)
            finally:
                _PINNED_DNS_CONTEXT.reset(token)

            if not response.is_redirect:
                return response

            location = response.headers.get("Location")
            base_url = str(response.request.url) if response.request else current_url
            await response.aclose()

            if not location:
                raise GitHubSSRFError(
                    "SSRF blocked: Redirect response missing Location header.",
                    status_code=400,
                )

            try:
                next_url, next_host, next_port, next_ips = validate_redirect_url_and_resolve(
                    location, base_url=base_url
                )
            except URLValidationError as exc:
                raise GitHubSSRFError(str(exc), status_code=400) from exc

            if hop >= MAX_GITHUB_REDIRECTS:
                raise GitHubAPIError(
                    f"GitHub API exceeded maximum safe redirects ({MAX_GITHUB_REDIRECTS}).",
                    status_code=502,
                )

            next_headers = httpx.Headers(request.headers)
            next_headers.pop("host", None)
            if next_host != current_host:
                next_headers.pop("authorization", None)

            next_method = request.method
            if response.status_code in (301, 302, 303) and next_method not in ("GET", "HEAD"):
                next_method = "GET"
                next_headers.pop("content-length", None)
                next_headers.pop("content-type", None)

            # Construct httpx.Request directly on host change so client-level default
            # headers (e.g. Authorization) are not re-injected after being stripped.
            request = httpx.Request(
                next_method,
                next_url,
                headers=next_headers,
                extensions=dict(request.extensions),
            )
            current_url, current_host, current_port, pinned_ips = (
                next_url,
                next_host,
                next_port,
                next_ips,
            )

        raise GitHubAPIError("GitHub redirect resolution failed.", status_code=502)

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """
        Execute an HTTP request with bounded retry logic for transient errors and rate limits.
        Never retries authentication, authorization, SSRF, or 404 failures.
        """
        max_attempts = max(1, int(settings.github_max_retries))
        min_wait = float(settings.github_retry_min_wait)
        max_wait = float(settings.github_retry_max_wait)
        use_pinned_flow = (
            isinstance(getattr(self.client, "_transport", None), SSRFPinnedHTTPTransport)
            or not getattr(self.client, "follow_redirects", False)
        )

        for attempt in range(max_attempts):
            try:
                if use_pinned_flow:
                    response = await self._send_with_ssrf_redirects(method, path, **kwargs)
                else:
                    response = await self.client.request(method, path, **kwargs)
            except (httpx.RequestError, httpx.TimeoutException) as exc:
                if attempt + 1 >= max_attempts:
                    raise GitHubAPIError(f"GitHub network request failed: {exc}") from exc
                wait_sec = min(max_wait, min_wait * (2 ** attempt))
                logger.warning(
                    "github_transient_network_retry",
                    method=method,
                    path=path,
                    attempt=attempt + 1,
                    wait_seconds=round(wait_sec, 2),
                )
                await asyncio.sleep(wait_sec)
                continue

            rate_info = self._extract_rate_limits(response)

            if rate_info["remaining"] is not None and rate_info["remaining"] < 10:
                logger.warning(
                    "github_rate_limit_low",
                    remaining=rate_info["remaining"],
                    reset=rate_info["reset"],
                )

            if response.status_code == 404:
                raise GitHubResourceNotFoundError(
                    "Repository or resource not found or private. Provide an authorized token for private access.",
                    status_code=404,
                )

            if response.status_code == 401:
                raise GitHubAuthenticationError(
                    "Invalid or expired GitHub access token.",
                    status_code=401,
                )

            if response.status_code == 403:
                msg = self._extract_error_message(response, "Access forbidden.")
                is_rate_limit = (
                    "rate limit" in msg.lower()
                    or "secondary rate limit" in msg.lower()
                    or rate_info["remaining"] == 0
                    or rate_info["retry_after"] is not None
                )
                if not is_rate_limit:
                    raise GitHubAuthenticationError(
                        f"GitHub authorization denied: {msg}",
                        status_code=403,
                    )

                wait_sec, abort_reason = self._compute_retry_wait(attempt, rate_info)
                if abort_reason or attempt + 1 >= max_attempts:
                    detail = abort_reason or f"GitHub API rate limit exceeded: {msg}"
                    raise GitHubRateLimitError(
                        detail,
                        status_code=403,
                        retry_after=rate_info["retry_after"],
                        reset_at=rate_info["reset"],
                    )

                logger.warning(
                    "github_rate_limit_retry",
                    status_code=403,
                    attempt=attempt + 1,
                    wait_seconds=round(wait_sec, 2),
                    remaining=rate_info["remaining"],
                )
                await asyncio.sleep(wait_sec)
                continue

            if response.status_code == 429:
                wait_sec, abort_reason = self._compute_retry_wait(attempt, rate_info)
                if abort_reason or attempt + 1 >= max_attempts:
                    detail = abort_reason or "GitHub API rate limit reached (HTTP 429)."
                    raise GitHubRateLimitError(
                        detail,
                        status_code=429,
                        retry_after=rate_info["retry_after"],
                        reset_at=rate_info["reset"],
                    )

                logger.warning(
                    "github_rate_limit_retry",
                    status_code=429,
                    attempt=attempt + 1,
                    wait_seconds=round(wait_sec, 2),
                    remaining=rate_info["remaining"],
                )
                await asyncio.sleep(wait_sec)
                continue

            if response.status_code >= 500:
                if attempt + 1 < max_attempts:
                    wait_sec = min(max_wait, min_wait * (2 ** attempt))
                    logger.warning(
                        "github_server_error_retry",
                        status_code=response.status_code,
                        attempt=attempt + 1,
                        wait_seconds=round(wait_sec, 2),
                    )
                    await asyncio.sleep(wait_sec)
                    continue

            if response.is_error:
                msg = self._extract_error_message(response, response.text[:200])
                raise GitHubAPIError(
                    f"GitHub API error {response.status_code}: {msg}",
                    status_code=response.status_code,
                )

            return response

        raise GitHubRateLimitError("GitHub API retry limit exhausted.", status_code=429)

    async def get_repository_metadata(self, owner: str, repo: str) -> Dict[str, Any]:
        """Fetch repository metadata: description, default branch, stars, size, visibility."""
        logger.info("fetching_repo_metadata", owner=owner, repo=repo)
        resp = await self._request("GET", f"/repos/{owner}/{repo}")
        data = resp.json()
        return {
            "name": data.get("name"),
            "owner": data.get("owner", {}).get("login"),
            "full_name": data.get("full_name"),
            "description": data.get("description"),
            "url": data.get("html_url"),
            "default_branch": data.get("default_branch", "main"),
            "is_private": data.get("private", False),
            "language": data.get("language"),
            "stars_count": data.get("stargazers_count", 0),
            "forks_count": data.get("forks_count", 0),
            "open_issues_count": data.get("open_issues_count", 0),
            "size_kb": data.get("size", 0),
        }

    async def get_latest_commit(self, owner: str, repo: str, branch: str) -> Dict[str, Any]:
        """Fetch the latest single commit metadata on the specified branch."""
        logger.info("fetching_latest_commit", owner=owner, repo=repo, branch=branch)
        resp = await self._request("GET", f"/repos/{owner}/{repo}/commits/{branch}")
        data = resp.json()
        commit_obj = data.get("commit", {})
        return {
            "sha": data.get("sha"),
            "message": commit_obj.get("message", "").strip(),
            "date": commit_obj.get("committer", {}).get("date"),
        }

    async def _traverse_subtrees(
        self,
        owner: str,
        repo: str,
        root_sha: str,
        max_requests: Optional[int] = None,
    ) -> GitTreeResult:
        """
        Fallback BFS traversal using non-recursive tree endpoints when GitHub truncates
        the single recursive tree response. Skips ignored directories to preserve quota.
        """
        request_budget = max_requests if max_requests is not None else int(settings.github_max_tree_requests)
        requests_used = 0
        queue: Deque[Tuple[str, str]] = deque([("", root_sha)])
        collected_files: List[Dict[str, Any]] = []
        seen_paths = set()

        while queue:
            if requests_used >= request_budget:
                raise GitHubTreeIncompleteError(
                    f"Repository tree retrieval incomplete: exceeded subtree API request budget ({request_budget})."
                )

            prefix, tree_sha = queue.popleft()
            requests_used += 1
            resp = await self._request("GET", f"/repos/{owner}/{repo}/git/trees/{tree_sha}")
            data = resp.json()

            if data.get("truncated", False):
                raise GitHubTreeIncompleteError(
                    f"Repository subtree at '{prefix or '/'}' is truncated and cannot be retrieved completely."
                )

            for item in data.get("tree", []):
                entry_path = item.get("path", "")
                if not entry_path:
                    continue
                full_path = f"{prefix}/{entry_path}" if prefix else entry_path
                item_type = item.get("type")

                if item_type == "tree":
                    if is_file_ignored(f"{full_path}/", is_dir=True):
                        continue
                    subtree_sha = item.get("sha")
                    if subtree_sha:
                        queue.append((full_path, subtree_sha))
                elif item_type == "blob":
                    if full_path in seen_paths:
                        continue
                    seen_paths.add(full_path)
                    blob_entry = dict(item)
                    blob_entry["path"] = full_path
                    collected_files.append(blob_entry)

        logger.info(
            "git_subtree_traversal_complete",
            owner=owner,
            repo=repo,
            total_files=len(collected_files),
            requests_used=requests_used,
        )
        return GitTreeResult(
            files=collected_files,
            complete=True,
            truncated=False,
            mode="subtree_traversal",
        )

    async def get_git_tree(self, owner: str, repo: str, commit_sha: str) -> GitTreeResult:
        """
        Fetch the git tree for a given commit SHA.
        Uses 1 recursive request first; if GitHub reports truncated=true, falls back
        to bounded non-recursive subtree BFS traversal. Raises GitHubTreeIncompleteError
        if complete retrieval cannot be achieved safely.
        """
        logger.info("fetching_git_tree", owner=owner, repo=repo, sha=commit_sha)
        resp = await self._request("GET", f"/repos/{owner}/{repo}/git/trees/{commit_sha}?recursive=1")
        data = resp.json()

        if data.get("truncated", False):
            logger.warning("git_tree_truncated_switching_to_subtree_traversal", owner=owner, repo=repo)
            return await self._traverse_subtrees(owner, repo, commit_sha)

        tree_items = data.get("tree", [])
        files = [item for item in tree_items if item.get("type") == "blob"]
        logger.info("git_tree_fetched", total_files=len(files), mode="recursive")
        return GitTreeResult(
            files=files,
            complete=True,
            truncated=False,
            mode="recursive",
        )

    async def get_blob_content(self, owner: str, repo: str, file_sha: str) -> Tuple[Optional[str], bool]:
        """
        Fetch the content of a blob by its SHA.
        Returns (content_str_or_none, is_binary).
        Respects size limits and handles empty files, base64 payloads, and binary detection.
        """
        resp = await self._request("GET", f"/repos/{owner}/{repo}/git/blobs/{file_sha}")
        data = resp.json()

        size_bytes = int(data.get("size") or 0)
        max_size_bytes = int(settings.max_file_size_kb) * 1024
        if size_bytes > max_size_bytes:
            return None, False

        encoding = (data.get("encoding") or "").lower()
        raw_content = data.get("content")

        if raw_content is None:
            if size_bytes == 0:
                return "", False
            raise GitHubAPIError(f"Blob '{file_sha}' returned no content.", status_code=502)

        if encoding == "base64":
            try:
                decoded_bytes = base64.b64decode(raw_content)
                if len(decoded_bytes) > max_size_bytes:
                    return None, False
                if b"\x00" in decoded_bytes:
                    return None, True
                try:
                    return decoded_bytes.decode("utf-8"), False
                except UnicodeDecodeError:
                    return decoded_bytes.decode("latin-1"), False
            except Exception as exc:
                raise GitHubAPIError(f"Failed to decode blob '{file_sha}': {exc}", status_code=502) from exc

        if encoding in ("utf-8", ""):
            if "\x00" in str(raw_content):
                return None, True
            return str(raw_content), False

        raise GitHubAPIError(
            f"Unsupported GitHub blob encoding '{encoding}' for blob '{file_sha}'.",
            status_code=502,
        )
