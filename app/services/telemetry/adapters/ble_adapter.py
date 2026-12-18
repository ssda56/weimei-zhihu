"""WeChat MiniProgram BLE 5.0 gateway relay adapter."""

from datetime import datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import now_mysql_naive
from app.schemas.common import DataSource
from app.schemas.telemetry import TelemetryIngestResponse
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope


async def ingest_ble_relay(
    session: AsyncSession,
    pipeline: TelemetryPipeline,
    *,
    device_uid: str,
    raw_hex: str | None = None,
    raw_json: dict[str, Any] | None = None,
    session_id: int | None = None,
    captured_at: datetime | None = None,
    received_at: datetime | None = None,
) -> TelemetryIngestResponse:
    """Adapt a BLE 5.0 gateway packet into a RawTelemetryEnvelope with HARDWARE_BLE provenance."""
    payload_format: Literal["hex20", "json"] = "hex20" if raw_hex else "json"
    envelope = RawTelemetryEnvelope(
        device_uid=device_uid.strip(),
        data_source=DataSource.HARDWARE_BLE,
        payload_format=payload_format,
        raw_hex=raw_hex,
        raw_json=raw_json,
        session_id=session_id,
        captured_at=captured_at,
        received_at=received_at or now_mysql_naive(),
    )
    return await pipeline.ingest(session, envelope)
