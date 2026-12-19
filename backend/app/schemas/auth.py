"""
RepoMind Schemas – Authentication & User Identity DTOs (Phase 9)
=================================================================
Validates registration, login, refresh requests, and user/token responses while
ensuring password hashes are never serialized in responses.
"""

from datetime import datetime
import re
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.auth import MAX_BCRYPT_PASSWORD_BYTES

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def normalize_and_validate_email(raw: str) -> str:
    cleaned = (raw or "").strip().lower()
    if not cleaned or len(cleaned) > 320 or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("Invalid email address format.")
    if not _EMAIL_RE.fullmatch(cleaned):
        raise ValueError("Invalid email address format.")
    return cleaned


class UserRegisterRequest(BaseModel):
    """Input payload for creating a new user account."""

    email: str = Field(..., max_length=320)
    password: str = Field(..., min_length=8, max_length=128)
    full_name: Optional[str] = Field(default=None, max_length=120)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        return normalize_and_validate_email(v)

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Password cannot be blank.")
        if len(v.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
            raise ValueError(
                f"Password must not exceed {MAX_BCRYPT_PASSWORD_BYTES} bytes in UTF-8 encoding."
            )
        return v

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = " ".join(v.strip().split())
        if any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("Full name contains invalid characters.")
        return cleaned or None


class UserLoginRequest(BaseModel):
    """Input payload for email/password authentication."""

    email: str = Field(..., max_length=320)
    password: str = Field(..., min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        return normalize_and_validate_email(v)


class RefreshTokenRequest(BaseModel):
    """Input payload for exchanging a refresh JWT for a fresh token pair."""

    refresh_token: str = Field(..., min_length=10, max_length=4096)

    @field_validator("refresh_token")
    @classmethod
    def validate_refresh_token_format(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 10 or any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("Invalid refresh token format.")
        return cleaned


class UserResponse(BaseModel):
    """Public-safe User response model (never exposes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    full_name: Optional[str] = None
    is_active: bool
    created_at: datetime


class AuthTokenResponse(BaseModel):
    """Access + refresh JWT pair paired with the authenticated user."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse
