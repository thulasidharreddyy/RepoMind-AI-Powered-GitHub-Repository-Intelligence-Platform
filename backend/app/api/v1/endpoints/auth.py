"""
RepoMind API – Authentication Endpoints (Phase 9)
==================================================
Provides user registration, credential login, JWT refresh, and current-user profile.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.database.session import get_db
from app.models.user import User
from app.schemas.auth import (
    AuthTokenResponse,
    RefreshTokenRequest,
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from app.schemas.error import error_responses
from app.security.auth import AuthenticationError
from app.security.rate_limit import rate_limit_authenticated
from app.services.auth_service import (
    AuthService,
    EmailAlreadyRegisteredError,
    InactiveUserError,
    InvalidCredentialsError,
)

router = APIRouter()


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(409, 429, 500, include_validation=True),
    summary="Register a new user account",
    description="Creates a new user with bcrypt-hashed password and returns initial JWT access and refresh tokens.",
)
async def register_user(
    payload: UserRegisterRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await AuthService.register_user(
            email=payload.email,
            password=payload.password,
            full_name=payload.full_name,
            db=db,
        )
    except EmailAlreadyRegisteredError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/login",
    response_model=AuthTokenResponse,
    responses=error_responses(401, 403, 408, 413, 429, 500, include_validation=True),
    summary="Authenticate with email and password",
    description="Verifies user credentials against bcrypt hashes and issues JWT access (30m) and refresh (7d) tokens.",
)
async def login_user(
    payload: UserLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await AuthService.authenticate_user(
            email=payload.email,
            password=payload.password,
            db=db,
        )
    except InactiveUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.post(
    "/refresh",
    response_model=AuthTokenResponse,
    responses=error_responses(401, 403, 429, 500, include_validation=True),
    summary="Refresh access and refresh tokens",
    description="Validates a signed refresh JWT and returns a newly issued access + refresh token pair.",
)
async def refresh_tokens(
    payload: RefreshTokenRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await AuthService.refresh_tokens(
            refresh_token=payload.refresh_token,
            db=db,
        )
    except InactiveUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.get(
    "/me",
    response_model=UserResponse,
    dependencies=[Depends(rate_limit_authenticated("auth_me", mode="read"))],
    responses=error_responses(401, 403, 429, 500),
    summary="Get authenticated user profile",
    description="Returns the profile of the currently authenticated user.",
)
async def read_current_user(
    current_user: User = Depends(get_current_user),
):
    return current_user
