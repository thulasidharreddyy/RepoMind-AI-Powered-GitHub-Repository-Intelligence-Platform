"""
RepoMind Security – Password Hashing & JWT Token Management (Phase 9)
======================================================================
Provides:
  - Direct `bcrypt` password hashing and constant-time verification without
    plaintext storage or silent truncation of passwords > 72 UTF-8 bytes.
  - Signed JWT access tokens (30 min default) and refresh tokens (7 days default)
    with explicit `iss`, `sub`, `jti`, `iat`, `exp`, and `token_type` claims.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import bcrypt
from jose import JWTError, jwt

from app.core.config import settings

JWT_ISSUER = "repomind"
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"
MAX_BCRYPT_PASSWORD_BYTES = 72
BCRYPT_WORK_FACTOR = 12

# Constant precomputed dummy hash so missing-user login verification performs real
# bcrypt work and mitigates user-enumeration timing differences.
_DUMMY_PASSWORD_HASH: bytes = bcrypt.hashpw(
    b"repomind-timing-defense-pad", bcrypt.gensalt(rounds=BCRYPT_WORK_FACTOR)
)


class AuthenticationError(Exception):
    """Raised when JWT validation fails or credentials cannot be verified."""


@dataclass(frozen=True)
class DecodedToken:
    """Validated JWT claims extracted strictly from signature-verified payloads."""

    user_id: UUID
    token_type: str
    jti: str
    expires_at: datetime


def hash_password(password: str) -> str:
    """Hash a validated plaintext password using bcrypt with per-password random salt."""
    if not password or not password.strip():
        raise ValueError("Password cannot be empty.")
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValueError(
            f"Password must not exceed {MAX_BCRYPT_PASSWORD_BYTES} bytes in UTF-8 encoding."
        )
    hashed = bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=BCRYPT_WORK_FACTOR))
    return hashed.decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify plaintext password against stored bcrypt hash cleanly."""
    if not password or not password_hash:
        return False
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_BCRYPT_PASSWORD_BYTES:
        return False
    try:
        return bool(bcrypt.checkpw(encoded, password_hash.encode("ascii")))
    except (ValueError, TypeError):
        return False


def constant_time_dummy_verify() -> None:
    """Execute dummy bcrypt comparison when no user matches a login email."""
    try:
        bcrypt.checkpw(b"dummy-password-check", _DUMMY_PASSWORD_HASH)
    except Exception:
        pass


def _create_token(
    *,
    user_id: UUID,
    token_type: str,
    expires_delta: timedelta,
) -> str:
    now = datetime.now(timezone.utc)
    expire = now + expires_delta
    payload = {
        "iss": JWT_ISSUER,
        "sub": str(user_id),
        "token_type": token_type,
        "jti": str(uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def create_access_token(
    user_id: UUID,
    *,
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed JWT access token defaulting to `ACCESS_TOKEN_EXPIRE_MINUTES` (30m)."""
    delta = (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=int(settings.access_token_expire_minutes))
    )
    return _create_token(user_id=user_id, token_type=ACCESS_TOKEN_TYPE, expires_delta=delta)


def create_refresh_token(
    user_id: UUID,
    *,
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed JWT refresh token defaulting to `REFRESH_TOKEN_EXPIRE_DAYS` (7d)."""
    delta = (
        expires_delta
        if expires_delta is not None
        else timedelta(days=int(settings.refresh_token_expire_days))
    )
    return _create_token(user_id=user_id, token_type=REFRESH_TOKEN_TYPE, expires_delta=delta)


def decode_token(token: str, *, expected_type: str) -> DecodedToken:
    """
    Decode and validate JWT signature, expiration, issuer, token_type, and subject UUID.
    Raises `AuthenticationError` on any invalid, expired, or wrong-type token.
    """
    if not token or not isinstance(token, str):
        raise AuthenticationError("Invalid or missing authentication token.")

    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
            issuer=JWT_ISSUER,
            options={
                "require_exp": True,
                "require_iat": True,
                "require_sub": True,
            },
        )
    except JWTError as exc:
        raise AuthenticationError("Invalid or expired authentication token.") from exc

    token_type = payload.get("token_type")
    if token_type != expected_type:
        raise AuthenticationError("Token type is not valid for this operation.")

    sub_raw = payload.get("sub")
    jti_raw = payload.get("jti")
    exp_raw = payload.get("exp")
    if not sub_raw or not jti_raw or exp_raw is None:
        raise AuthenticationError("Token payload is missing required claims.")

    try:
        user_id = UUID(str(sub_raw))
        expires_at = datetime.fromtimestamp(float(exp_raw), tz=timezone.utc)
    except (ValueError, TypeError, OverflowError) as exc:
        raise AuthenticationError("Token subject or expiration claim is malformed.") from exc

    return DecodedToken(
        user_id=user_id,
        token_type=str(token_type),
        jti=str(jti_raw),
        expires_at=expires_at,
    )
