"""Argon2id password hashing, JWT token utilities, and RBAC role definitions."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import Settings

_password_hasher = PasswordHasher()


class UserRole(StrEnum):
    """Strict RBAC roles enforced across all routes and AI pipelines."""

    DOCTOR = "DOCTOR"
    PATIENT = "PATIENT"


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Decoded JWT identity payload."""

    user_id: int
    username: str
    full_name: str
    role: UserRole
    linked_patient_id: int | None


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against its Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except VerifyMismatchError:
        return False


def create_access_token(payload: TokenPayload, settings: Settings) -> str:
    """Issue a signed HS256 JWT access token."""
    now = datetime.now(tz=UTC)
    claims = {
        "sub": str(payload.user_id),
        "username": payload.username,
        "full_name": payload.full_name,
        "role": payload.role.value,
        "linked_patient_id": payload.linked_patient_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(claims, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> TokenPayload:
    """Decode and validate a JWT access token."""
    claims = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    linked_raw = claims.get("linked_patient_id")
    return TokenPayload(
        user_id=int(claims["sub"]),
        username=str(claims["username"]),
        full_name=str(claims["full_name"]),
        role=UserRole(str(claims["role"])),
        linked_patient_id=int(linked_raw) if linked_raw is not None else None,
    )
