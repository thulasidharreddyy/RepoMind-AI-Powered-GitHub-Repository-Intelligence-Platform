"""
RepoMind API Dependencies – JWT Authentication & Ownership Enforcement (Phase 9)
=================================================================================
Reusable FastAPI security dependencies validating Bearer access JWTs and loading
the active authenticated user cleanly.
"""

from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.user import User
from app.security.auth import ACCESS_TOKEN_TYPE, AuthenticationError, decode_token

_bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Validate Bearer JWT access token and return the active owning `User`.
    Rejects missing, malformed, expired, invalid-signature, or refresh-typed tokens
    with HTTP 401 (`WWW-Authenticate: Bearer`), and inactive users with HTTP 403.
    """
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise _unauthorized("Missing authentication credentials.")

    try:
        decoded = decode_token(credentials.credentials, expected_type=ACCESS_TOKEN_TYPE)
    except AuthenticationError as exc:
        raise _unauthorized(str(exc)) from exc

    user = (
        await db.execute(select(User).where(User.id == decoded.user_id))
    ).scalar_one_or_none()
    if user is None:
        raise _unauthorized("Invalid authentication credentials.")
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )
    return user
