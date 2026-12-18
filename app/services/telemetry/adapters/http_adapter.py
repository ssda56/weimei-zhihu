"""HTTP REST transport adapter (thin wrapper producing RawTelemetryEnvelope)."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import now_mysql_naive
from app.schemas.telemetry import TelemetryIngestRequest, TelemetryIngestResponse
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope


async def ingest_http_telemetry(
    session: AsyncSession,
    pipeline: TelemetryPipeline,
    req: TelemetryIngestRequest,
) -> TelemetryIngestResponse:
    """Convert an HTTP ingest request into a RawTelemetryEnvelope and invoke pipeline."""
    envelope = RawTelemetryEnvelope(
        device_uid=req.device_uid.strip(),
        data_source=req.data_source,
        payload_format=req.payload_format,
        raw_hex=req.raw_hex,
        raw_json=req.raw_json,
        boot_epoch=req.boot_epoch,
        session_id=req.session_id,
        captured_at=req.captured_at,
        received_at=req.received_at or now_mysql_naive(),
    )
    return await pipeline.ingest(session, envelope)
