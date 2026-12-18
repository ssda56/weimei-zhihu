"""Clinical alerts & SOS acknowledgement routes."""

from fastapi import APIRouter

router = APIRouter(prefix="/alerts", tags=["alerts"])
