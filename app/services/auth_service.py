"""Authentication & RBAC service (Argon2id + JWT)."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import (
    TokenPayload,
    UserRole,
    create_access_token,
    hash_password,
    verify_password,
)
from app.models import Patient, User
from app.schemas.auth import AuthTokenResponse, LoginRequest, RegisterRequest, UserInfoResponse

logger = get_logger(__name__)


def _to_user_info(user: User) -> UserInfoResponse:
    return UserInfoResponse(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=UserRole(user.role),
        linked_patient_id=user.linked_patient_id,
        is_active=user.is_active,
    )


def _issue_token_response(user: User, settings: Settings) -> AuthTokenResponse:
    payload = TokenPayload(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=UserRole(user.role),
        linked_patient_id=user.linked_patient_id,
    )
    token = create_access_token(payload, settings)
    return AuthTokenResponse(
        access_token=token,
        token=token,
        token_type="bearer",
        user=_to_user_info(user),
    )


async def register_user(
    session: AsyncSession,
    req: RegisterRequest,
    settings: Settings,
) -> AuthTokenResponse:
    """Register a new DOCTOR or PATIENT account using Argon2id password hashing."""
    username = req.username.strip()
    existing = await session.scalar(select(User).where(User.username == username))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{username}' is already registered",
        )

    linked_patient_id = req.linked_patient_id
    if req.role == UserRole.DOCTOR:
        linked_patient_id = None
    elif linked_patient_id is not None:
        patient = await session.scalar(select(Patient).where(Patient.id == linked_patient_id))
        if patient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Linked patient {linked_patient_id} not found",
            )

    user = User(
        username=username,
        password_hash=hash_password(req.password),
        full_name=req.full_name.strip(),
        role=req.role.value,
        linked_patient_id=linked_patient_id,
        is_active=True,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)

    logger.info("user_registered", user_id=user.id, username=user.username, role=user.role)
    return _issue_token_response(user, settings)


async def authenticate_user(
    session: AsyncSession,
    req: LoginRequest,
    settings: Settings,
) -> AuthTokenResponse:
    """Verify credentials against Argon2id hash and return a signed JWT."""
    username = req.username.strip()
    user = await session.scalar(select(User).where(User.username == username))
    if user is None or not verify_password(req.password, user.password_hash):
        logger.warning("login_failed", username=username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    logger.info("user_logged_in", user_id=user.id, username=user.username, role=user.role)
    return _issue_token_response(user, settings)


async def get_current_user_info(
    session: AsyncSession,
    token_payload: TokenPayload,
) -> UserInfoResponse:
    """Load fresh user profile from DB for /auth/me."""
    user = await session.scalar(select(User).where(User.id == token_payload.user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user no longer exists",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )
    return _to_user_info(user)
