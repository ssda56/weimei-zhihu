"""Verify-Before-Emit AI clinical decision SSE & report routes."""

from fastapi import APIRouter

router = APIRouter(prefix="/ai", tags=["ai"])
