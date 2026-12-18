"""Pydantic v2 request and response schemas for authentication & RBAC."""

from pydantic import BaseModel, Field

from app.core.security import UserRole


class RegisterRequest(BaseModel):
    """Account registration payload (Argon2id password hashed on server)."""

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    full_name: str = Field(min_length=1, max_length=64)
    role: UserRole = UserRole.PATIENT
    linked_patient_id: int | None = None


class LoginRequest(BaseModel):
    """Username/password login credentials."""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserInfoResponse(BaseModel):
    """Authenticated user identity and RBAC binding."""

    user_id: int
    username: str
    full_name: str
    role: UserRole
    linked_patient_id: int | None = None
    is_active: bool = True


class AuthTokenResponse(BaseModel):
    """JWT access token response returned by register & login."""

    access_token: str
    token: str
    token_type: str = "bearer"
    user: UserInfoResponse
