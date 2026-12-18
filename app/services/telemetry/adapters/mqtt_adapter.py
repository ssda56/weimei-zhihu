"""Optional plug-and-play MQTT telemetry adapter (safely disabled when broker host is empty)."""

import json
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.models.base import now_mysql_naive
from app.schemas.common import DataSource
from app.schemas.telemetry import TelemetryIngestResponse, normalize_to_naive_utc
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope

logger = get_logger(__name__)


class MqttTelemetryAdapter:
    """Optional MQTT subscription bridge; no-ops safely when `MQTT_BROKER_HOST` is unset."""

    def __init__(self, settings: Settings, pipeline: TelemetryPipeline) -> None:
        self._settings = settings
        self._pipeline = pipeline
        self._running = False

    @property
    def enabled(self) -> bool:
        return bool(self._settings.mqtt_broker_host)

    @property
    def running(self) -> bool:
        return self._running

    async def start(self) -> None:
        """Start MQTT listener if configured, otherwise remain safely disabled."""
        if not self.enabled:
            logger.info("mqtt_adapter_disabled", reason="mqtt_broker_host_unset")
            return
        self._running = True
        logger.info(
            "mqtt_adapter_ready",
            broker_host=self._settings.mqtt_broker_host,
            broker_port=self._settings.mqtt_broker_port,
            topic_prefix=self._settings.mqtt_topic_prefix,
        )

    async def stop(self) -> None:
        """Gracefully stop MQTT listener."""
        if self._running:
            self._running = False
            logger.info("mqtt_adapter_stopped")

    async def handle_message(
        self,
        session: AsyncSession,
        *,
        topic: str,
        payload: bytes,
        session_id: int | None = None,
        captured_at: datetime | None = None,
    ) -> TelemetryIngestResponse:
        """Parse an incoming MQTT topic message `<prefix>/<device_uid>` and feed the pipeline."""
        device_uid = topic.rstrip("/").split("/")[-1]
        text = payload.decode("utf-8", errors="ignore").strip()
        if text.startswith("{"):
            parsed: dict[str, Any] = json.loads(text)
            msg_session_id = session_id
            if msg_session_id is None and parsed.get("session_id") is not None:
                msg_session_id = int(parsed["session_id"])
            msg_captured_at = normalize_to_naive_utc(captured_at)
            if msg_captured_at is None and isinstance(parsed.get("captured_at"), str):
                iso_str = parsed["captured_at"].strip()
                if iso_str:
                    if iso_str.endswith("Z"):
                        iso_str = iso_str[:-1] + "+00:00"
                    msg_captured_at = normalize_to_naive_utc(datetime.fromisoformat(iso_str))
            envelope = RawTelemetryEnvelope(
                device_uid=str(parsed.get("device_uid") or device_uid),
                data_source=DataSource.HARDWARE_WIFI,
                payload_format="json",
                raw_json=parsed,
                session_id=msg_session_id,
                captured_at=msg_captured_at,
                received_at=now_mysql_naive(),
            )
        else:
            envelope = RawTelemetryEnvelope(
                device_uid=device_uid,
                data_source=DataSource.HARDWARE_WIFI,
                payload_format="hex20",
                raw_hex=text,
                session_id=session_id,
                captured_at=captured_at,
                received_at=now_mysql_naive(),
            )
        return await self._pipeline.ingest(session, envelope)
