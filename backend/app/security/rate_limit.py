"""
RepoMind Security – Concurrency-Safe Rate Limiting & Trusted Proxy Policy (Phase 11)
====================================================================================
Implements in-process sliding/moving-window rate limiting using `slowapi` and `limits`
for RepoMind's documented single-worker Uvicorn deployment (`--workers 1`).

Design guarantees:
  - Uses `MovingWindowRateLimiter` (`limits.storage.MemoryStorage`) via `slowapi.Limiter`
    to prevent fixed-window boundary burst bypasses.
  - Serializes limit evaluation + counter increment inside a dedicated `asyncio.Lock`
    so high-concurrency request bursts cannot race past configured thresholds.
  - Rejects `X-Forwarded-For` / `X-Real-IP` spoofing by default: forwarded headers are
    honored ONLY when `RATE_LIMIT_TRUST_PROXY_HEADERS=true` AND the direct peer socket IP
    falls within `RATE_LIMIT_TRUSTED_PROXIES` (walking right-to-left past trusted hops).
  - Never includes plaintext credentials, emails, JWTs, or PATs in keys, logs, or 429 JSON.

Documented limitation:
  - Counters reside in process memory and assume `--workers 1`; restarting the worker
    clears active windows, and multi-worker deployments require shared Redis storage.
"""

import asyncio
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import math
import time
from typing import Iterable, List, Optional, Tuple
from weakref import WeakKeyDictionary

from fastapi import Depends, Request, Response
from limits import RateLimitItem, parse
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.wrappers import Limit

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.logging import get_logger
from app.models.user import User
from app.schemas.auth import normalize_and_validate_email

logger = get_logger(__name__)

MAX_LOGIN_BODY_BYTES = 65536
_RATE_LIMIT_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
_STORAGE = MemoryStorage()
_MOVING_LIMITER = MovingWindowRateLimiter(_STORAGE)


def _get_rate_limit_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _RATE_LIMIT_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _RATE_LIMIT_LOCKS[loop] = lock
    return lock


def _parse_ip(raw: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    # Strip optional IPv4 port suffix (e.g. 203.0.113.5:43123) or IPv6 brackets
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1 : cleaned.index("]")]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _trusted_networks() -> List[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: List[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in (settings.rate_limit_trusted_proxies or "").split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            nets.append(ipaddress.ip_network(cleaned, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted_proxy(
    addr: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address],
    networks: List[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    if addr is None or not networks:
        return False
    return any(addr in net for net in networks)


def get_client_ip(request: Request) -> str:
    """
    Resolve client IP safely.
    Forwarded headers (`X-Forwarded-For`, `X-Real-IP`) are ignored unless BOTH:
      1. `settings.rate_limit_trust_proxy_headers` is `True`, AND
      2. the direct socket peer (`request.client.host`) belongs to
         `settings.rate_limit_trusted_proxies`.
    """
    peer_host = (request.client.host if request.client else "") or "unknown"
    peer_addr = _parse_ip(peer_host)
    canonical_peer = str(peer_addr) if peer_addr is not None else peer_host

    if not settings.rate_limit_trust_proxy_headers:
        return canonical_peer

    trusted_nets = _trusted_networks()
    if not _is_trusted_proxy(peer_addr, trusted_nets):
        return canonical_peer

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        # Walk right-to-left: strip trusted hops until we hit the rightmost untrusted client IP.
        # Stop immediately on corrupt/unparseable hops instead of trusting anything further left.
        candidates = [part.strip() for part in xff.split(",") if part.strip()]
        for raw_hop in reversed(candidates):
            parsed_hop = _parse_ip(raw_hop)
            if parsed_hop is None:
                break
            if not _is_trusted_proxy(parsed_hop, trusted_nets):
                return str(parsed_hop)

    x_real = request.headers.get("x-real-ip", "")
    parsed_real = _parse_ip(x_real)
    if parsed_real is not None and not _is_trusted_proxy(parsed_real, trusted_nets):
        return str(parsed_real)

    return canonical_peer


def create_app_limiter() -> Limiter:
    """Create the shared `slowapi.Limiter` registered on `app.state.limiter`."""
    return Limiter(
        key_func=get_client_ip,
        storage_uri="memory://",
        strategy="moving-window",
        headers_enabled=True,
    )


limiter = create_app_limiter()


@dataclass(frozen=True)
class RateLimitBucket:
    """Single `(scope, key, rule)` quota evaluated atomically during request gating."""

    scope: str
    key: str
    rule: str
    detail: str = "Rate limit exceeded. Please try again later."


class RateLimitExceededError(RateLimitExceeded):
    """
    `slowapi.errors.RateLimitExceeded` subclass carrying exact computed rate headers
    and generic safe public messaging so 429 responses match RepoMind error contracts.
    """

    def __init__(
        self,
        *,
        limit_spec: str,
        limit_amount: int,
        remaining: int,
        reset_epoch: int,
        retry_after: int,
        detail: str,
    ) -> None:
        wrapped = Limit(
            limit=parse(limit_spec),
            key_func=lambda: "repomind",
            scope="repomind",
            per_method=False,
            methods=None,
            error_message=detail,
            exempt_when=None,
            cost=1,
            override_defaults=True,
        )
        super().__init__(wrapped)
        self.detail = detail
        self.retry_after = retry_after
        self.headers = {
            "Retry-After": str(retry_after),
            "X-RateLimit-Limit": str(limit_amount),
            "X-RateLimit-Remaining": str(max(0, remaining)),
            "X-RateLimit-Reset": str(reset_epoch),
        }


def _select_tighter_headers(existing: Optional[dict], candidate: dict) -> dict:
    """Keep the tighter remaining quota when merging two sequential login rate-limit stages."""
    if not existing:
        return candidate
    try:
        cur_rem = int(existing["X-RateLimit-Remaining"])
        cand_rem = int(candidate["X-RateLimit-Remaining"])
        cur_lim = int(existing["X-RateLimit-Limit"])
        cand_lim = int(candidate["X-RateLimit-Limit"])
    except (KeyError, TypeError, ValueError):
        return candidate
    if cand_rem < cur_rem or (cand_rem == cur_rem and cand_lim <= cur_lim):
        return candidate
    return existing


def _compute_headers(item: RateLimitItem, reset_time: float, remaining: int) -> Tuple[int, int, int]:
    now = time.time()
    retry_after = max(1, int(math.ceil(max(0.0, reset_time - now))))
    reset_epoch = max(int(math.ceil(reset_time)), int(now) + retry_after)
    return retry_after, reset_epoch, max(0, int(remaining))


async def enforce_rate_limits(
    buckets: Iterable[RateLimitBucket],
    *,
    request: Optional[Request] = None,
    response: Optional[Response] = None,
) -> None:
    """
    Atomically test and increment all `buckets` inside `_RATE_LIMIT_LOCK`.
    Tests all buckets first so rejecting a stricter secondary limit does not
    over-consume unrelated buckets, then records hits atomically when allowed.
    """
    if not settings.rate_limit_enabled:
        return

    parsed_buckets: List[Tuple[RateLimitBucket, RateLimitItem]] = [
        (bucket, parse(bucket.rule)) for bucket in buckets
    ]
    if not parsed_buckets:
        return

    async with _get_rate_limit_lock():
        # Phase 1: Verify every bucket has remaining capacity before mutating any state.
        for bucket, item in parsed_buckets:
            if not _MOVING_LIMITER.test(item, bucket.scope, bucket.key):
                stats = _MOVING_LIMITER.get_window_stats(item, bucket.scope, bucket.key)
                retry_after, reset_epoch, remaining = _compute_headers(
                    item, stats.reset_time, stats.remaining
                )
                logger.warning(
                    "rate_limit_exceeded",
                    scope=bucket.scope,
                    limit=bucket.rule,
                    retry_after=retry_after,
                )
                raise RateLimitExceededError(
                    limit_spec=bucket.rule,
                    limit_amount=item.amount,
                    remaining=remaining,
                    reset_epoch=reset_epoch,
                    retry_after=retry_after,
                    detail=bucket.detail,
                )

        # Phase 2: All checks passed -> increment atomically while still holding the lock.
        tightest_header: Optional[Tuple[int, int, int, int]] = None
        for bucket, item in parsed_buckets:
            _MOVING_LIMITER.hit(item, bucket.scope, bucket.key)
            stats = _MOVING_LIMITER.get_window_stats(item, bucket.scope, bucket.key)
            retry_after, reset_epoch, remaining = _compute_headers(
                item, stats.reset_time, stats.remaining
            )
            if tightest_header is None or remaining < tightest_header[1]:
                tightest_header = (item.amount, remaining, reset_epoch, retry_after)

    if tightest_header is not None:
        limit_amount, remaining, reset_epoch, _ = tightest_header
        hdrs = {
            "X-RateLimit-Limit": str(limit_amount),
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(reset_epoch),
        }
        existing_hdrs = (
            getattr(request.state, "rate_limit_headers", None)
            if request is not None
            else None
        )
        merged_hdrs = _select_tighter_headers(existing_hdrs, hdrs)
        if response is not None:
            for k, v in merged_hdrs.items():
                response.headers[k] = v
        if request is not None:
            request.state.rate_limit_headers = merged_hdrs


def reset_rate_limiter() -> None:
    """Clear all in-memory rate-limit counters (intended strictly for deterministic tests)."""
    _STORAGE.reset()
    _RATE_LIMIT_LOCKS.clear()


def _hash_identifier(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _extract_email_digest_from_bytes(raw_body: bytes) -> Optional[str]:
    """
    Parse a bounded (`<= MAX_LOGIN_BODY_BYTES`) UTF-8 JSON object body and return
    a SHA-256 normalized-email digest if and only if a valid email string is present.
    Never logs or echoes emails, passwords, or raw payload bytes.
    """
    if not raw_body or len(raw_body) > MAX_LOGIN_BODY_BYTES:
        return None
    try:
        decoded_text = raw_body.decode("utf-8")
        parsed = json.loads(decoded_text)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None

    if not isinstance(parsed, dict):
        return None

    email = parsed.get("email")
    if not isinstance(email, str):
        return None

    try:
        cleaned = normalize_and_validate_email(email)
    except ValueError:
        return None

    return _hash_identifier(cleaned)


async def _inspect_login_rate_identity(request: Request) -> Tuple[Optional[str], bool]:
    """
    Inspect `/auth/login` request size and cached body without echoing or logging
    emails/passwords/raw bytes. Returns `(normalized_email_digest_or_None, is_oversized)`.
    """
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            if int(raw_content_length) > MAX_LOGIN_BODY_BYTES:
                return None, True
        except ValueError:
            pass

    try:
        raw_body = await request.body()
    except Exception:
        return None, False

    if len(raw_body) > MAX_LOGIN_BODY_BYTES:
        return None, True
    return _extract_email_digest_from_bytes(raw_body), False


async def _extract_normalized_email_digest(request: Request) -> Optional[str]:
    """Return validated normalized email SHA-256 digest when safely extractable."""
    digest, is_oversized = await _inspect_login_rate_identity(request)
    if is_oversized:
        return None
    return digest


_LOGIN_LIMIT_DETAIL = "Too many authentication attempts. Please try again later."


def _build_login_ip_bucket(ip: str) -> RateLimitBucket:
    return RateLimitBucket(
        scope="auth_login_ip",
        key=ip,
        rule=settings.rate_limit_auth_login,
        detail=_LOGIN_LIMIT_DETAIL,
    )


def _build_login_secondary_bucket(
    ip: str, raw_body: bytes, *, is_oversized: bool
) -> RateLimitBucket:
    email_digest = None if is_oversized else _extract_email_digest_from_bytes(raw_body)
    if email_digest and not is_oversized:
        return RateLimitBucket(
            scope="auth_login_account",
            key=email_digest,
            rule=settings.rate_limit_auth_login_account,
            detail=_LOGIN_LIMIT_DETAIL,
        )
    return RateLimitBucket(
        scope="auth_login_malformed_ip",
        key=ip,
        rule=settings.rate_limit_auth_malformed_login,
        detail=_LOGIN_LIMIT_DETAIL,
    )


async def enforce_login_ip_admission(
    request: Request,
    *,
    response: Optional[Response] = None,
) -> str:
    """
    Stage A of `/api/v1/auth/login` admission: resolve the client IP using trusted-proxy
    rules and atomically enforce `auth_login_ip` BEFORE awaiting any request body bytes.
    Returns the resolved canonical client IP for reuse in Stage B.
    """
    ip = get_client_ip(request)
    await enforce_rate_limits(
        [_build_login_ip_bucket(ip)],
        request=request,
        response=response,
    )
    return ip


async def enforce_login_post_body_rate_limit(
    request: Request,
    raw_body: bytes,
    *,
    is_oversized: bool,
    client_ip: Optional[str] = None,
    response: Optional[Response] = None,
) -> None:
    """
    Stage B of `/api/v1/auth/login` protection AFTER bounded body receipt:
      - Does NOT re-consume `auth_login_ip` (already checked/consumed in Stage A).
      - Applies SHA-256 normalized-email `auth_login_account` when a valid email is extracted.
      - Applies IP-scoped fallback `auth_login_malformed_ip` otherwise (never a global bucket).
    """
    ip = client_ip or get_client_ip(request)
    await enforce_rate_limits(
        [_build_login_secondary_bucket(ip, raw_body, is_oversized=is_oversized)],
        request=request,
        response=response,
    )


async def enforce_login_rate_limit_bytes(
    request: Request,
    raw_body: bytes,
    *,
    is_oversized: bool,
    include_ip: bool = True,
    response: Optional[Response] = None,
) -> None:
    """
    Enforce `/api/v1/auth/login` brute-force protection BEFORE JSON schema validation:
      1. When `include_ip=True` (direct non-middleware callers), atomically evaluates
         `auth_login_ip` together with the Stage B bucket.
      2. When `include_ip=False` (after Stage A admission), evaluates Stage B only.
    """
    if not include_ip:
        await enforce_login_post_body_rate_limit(
            request,
            raw_body,
            is_oversized=is_oversized,
            response=response,
        )
        return

    ip = get_client_ip(request)
    buckets = [
        _build_login_ip_bucket(ip),
        _build_login_secondary_bucket(ip, raw_body, is_oversized=is_oversized),
    ]
    await enforce_rate_limits(buckets, request=request, response=response)


async def enforce_auth_register_rate_limit(
    request: Request, *, response: Optional[Response] = None
) -> None:
    ip = get_client_ip(request)
    await enforce_rate_limits(
        [
            RateLimitBucket(
                scope="auth_register_ip",
                key=ip,
                rule=settings.rate_limit_auth_register,
                detail="Too many registration attempts. Please try again later.",
            )
        ],
        request=request,
        response=response,
    )


async def enforce_auth_refresh_rate_limit(
    request: Request, *, response: Optional[Response] = None
) -> None:
    ip = get_client_ip(request)
    await enforce_rate_limits(
        [
            RateLimitBucket(
                scope="auth_refresh_ip",
                key=ip,
                rule=settings.rate_limit_auth_refresh,
                detail="Too many token refresh attempts. Please try again later.",
            )
        ],
        request=request,
        response=response,
    )


def rate_limit_auth_register():
    """Per-IP protection for `POST /api/v1/auth/register` against account-creation spam."""

    async def _dependency(request: Request, response: Response) -> None:
        await enforce_auth_register_rate_limit(request, response=response)

    return _dependency


def rate_limit_auth_login():
    """Dependency helper enforcing composite `/auth/login` limits when invoked directly."""

    async def _dependency(request: Request, response: Response) -> None:
        email_digest, is_oversized = await _inspect_login_rate_identity(request)
        raw_body = b"" if is_oversized else await request.body()
        await enforce_login_rate_limit_bytes(
            request, raw_body, is_oversized=is_oversized, response=response
        )

    return _dependency


def rate_limit_auth_refresh():
    """Per-IP moving-window limit for `POST /api/v1/auth/refresh`."""

    async def _dependency(request: Request, response: Response) -> None:
        await enforce_auth_refresh_rate_limit(request, response=response)

    return _dependency


def rate_limit_public_ip(scope: str, setting_attr: str):
    """Per-IP limit for unauthenticated public or pre-auth endpoints."""

    async def _dependency(request: Request, response: Response) -> None:
        ip = get_client_ip(request)
        rule = getattr(settings, setting_attr)
        await enforce_rate_limits(
            [RateLimitBucket(scope=scope, key=ip, rule=rule)],
            request=request,
            response=response,
        )

    return _dependency


def rate_limit_authenticated(scope: str, mode: str = "read"):
    """
    Rate limit authenticated endpoints by verified `user.id` after `get_current_user`
    succeeds (preserving 401/403 before rate checks and respecting test overrides)
    plus an elevated pre-auth IP ceiling against invalid-Bearer floods.
    """
    rule_attr = (
        "rate_limit_authenticated_write"
        if mode == "write"
        else "rate_limit_authenticated_read"
    )

    async def _preauth_ip_guard(request: Request) -> None:
        ip = get_client_ip(request)
        await enforce_rate_limits(
            [
                RateLimitBucket(
                    scope="preauth_ip",
                    key=ip,
                    rule=settings.rate_limit_preauth_ip,
                    detail="Too many requests from this client IP. Please try again later.",
                )
            ]
        )

    async def _dependency(
        request: Request,
        response: Response,
        _: None = Depends(_preauth_ip_guard),
        current_user: User = Depends(get_current_user),
    ) -> None:
        rule = getattr(settings, rule_attr)
        await enforce_rate_limits(
            [
                RateLimitBucket(
                    scope=f"user_{scope}",
                    key=str(current_user.id),
                    rule=rule,
                    detail="Rate limit exceeded for your account. Please slow down.",
                )
            ],
            request=request,
            response=response,
        )

    return _dependency
