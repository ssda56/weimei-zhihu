"""Auth route module (register / login / me)."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_db_session
from app.core.config import Settings
from app.core.security import TokenPayload
from app.schemas.auth import AuthTokenResponse, LoginRequest, RegisterRequest, UserInfoResponse
from app.services.auth_service import authenticate_user, get_current_user_info, register_user

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthTokenResponse:
    """Register a DOCTOR or PATIENT account (Argon2id hashed)."""
    return await register_user(session, payload, settings)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthTokenResponse:
    """Authenticate credentials and issue a signed JWT access token."""
    return await authenticate_user(session, payload, settings)


@router.get("/me", response_model=UserInfoResponse)
async def read_me(
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UserInfoResponse:
    """Return the currently authenticated user's profile and RBAC role."""
    return await get_current_user_info(session, current_user)
