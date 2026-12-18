"""Hardware telemetry ingest, history, simulator, SOS, and WebSocket routes."""

from fastapi import APIRouter

router = APIRouter(tags=["telemetry"])
