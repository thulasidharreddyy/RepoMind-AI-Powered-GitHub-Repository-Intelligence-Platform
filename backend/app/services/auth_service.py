"""
RepoMind Services – User Registration, Authentication & Token Refresh (Phase 9)
================================================================================
Handles account creation, generic credential verification without email
enumeration, bcrypt hashing, and refresh-token rotation.
"""

from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.models.user import User
from app.security.auth import (
    REFRESH_TOKEN_TYPE,
    AuthenticationError,
    constant_time_dummy_verify,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)

logger = get_logger(__name__)


class EmailAlreadyRegisteredError(Exception):
    """Raised when attempting to register with an email already in use."""


class InvalidCredentialsError(AuthenticationError):
    """Raised when login fails due to missing account or mismatched password."""


class InactiveUserError(AuthenticationError):
    """Raised when an existing user account has been deactivated."""


def _build_token_payload(user: User) -> dict:
    return {
        "access_token": create_access_token(user.id),
        "refresh_token": create_refresh_token(user.id),
        "token_type": "bearer",
        "expires_in": int(settings.access_token_expire_minutes) * 60,
        "user": user,
    }


class AuthService:
    """User registration, credential verification, and JWT token lifecycle service."""

    @staticmethod
    async def register_user(
        *,
        email: str,
        password: str,
        full_name: Optional[str],
        db: AsyncSession,
    ) -> dict:
        existing = (
            await db.execute(select(User.id).where(User.email == email))
        ).scalar_one_or_none()
        if existing is not None:
            raise EmailAlreadyRegisteredError("An account with this email already exists.")

        user = User(
            email=email,
            full_name=full_name,
            password_hash=hash_password(password),
            is_active=True,
        )
        db.add(user)
        try:
            await db.commit()
            await db.refresh(user)
        except IntegrityError as exc:
            await db.rollback()
            raise EmailAlreadyRegisteredError(
                "An account with this email already exists."
            ) from exc

        logger.info("user_registered", user_id=str(user.id))
        return _build_token_payload(user)

    @staticmethod
    async def authenticate_user(
        *,
        email: str,
        password: str,
        db: AsyncSession,
    ) -> dict:
        user = (
            await db.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()

        if user is None:
            constant_time_dummy_verify()
            raise InvalidCredentialsError("Invalid email or password.")

        if not verify_password(password, user.password_hash):
            raise InvalidCredentialsError("Invalid email or password.")

        if not user.is_active:
            raise InactiveUserError("User account is inactive.")

        logger.info("user_authenticated", user_id=str(user.id))
        return _build_token_payload(user)

    @staticmethod
    async def refresh_tokens(
        *,
        refresh_token: str,
        db: AsyncSession,
    ) -> dict:
        decoded = decode_token(refresh_token, expected_type=REFRESH_TOKEN_TYPE)
        user = await db.get(User, decoded.user_id)
        if user is None:
            raise InvalidCredentialsError("Invalid or expired authentication token.")
        if not user.is_active:
            raise InactiveUserError("User account is inactive.")
        return _build_token_payload(user)
