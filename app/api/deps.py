"""FastAPI dependency injection helpers for DB sessions, JWT auth, and RBAC."""

from collections.abc import AsyncIterator
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole, decode_access_token
from app.models import Wound

_bearer_scheme = HTTPBearer(auto_error=False)


def get_app_settings(request: Request) -> Settings:
    """Return app-scoped settings if injected on `app.state`, else global settings."""
    injected: Settings | None = getattr(request.app.state, "settings", None)
    return injected if injected is not None else get_settings()


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async SQLAlchemy session from the application DatabaseManager."""
    db: DatabaseManager = request.app.state.db
    async for session in db.get_session():
        yield session


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> TokenPayload:
    """Validate Bearer JWT and return the authenticated identity."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
        )
    try:
        return decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
        ) from exc


def require_doctor(
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
) -> TokenPayload:
    """Enforce DOCTOR role for clinician-only routes."""
    if current_user.role != UserRole.DOCTOR:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Clinician (DOCTOR) role required",
        )
    return current_user


async def authorize_wound_access(
    wound_id: int,
    current_user: TokenPayload,
    session: AsyncSession,
) -> Wound:
    """Load a Wound and enforce strict RBAC (PATIENT may only access own wounds)."""
    wound = await session.scalar(select(Wound).where(Wound.id == wound_id))
    if wound is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wound not found")
    if (
        current_user.role == UserRole.PATIENT
        and wound.patient_id != current_user.linked_patient_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this wound record",
        )
    return wound
