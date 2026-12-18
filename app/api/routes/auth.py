"""Auth route module (register / login / me)."""

from fastapi import APIRouter

router = APIRouter(prefix="/auth", tags=["auth"])
