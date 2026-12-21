"""ESP32-S3 4-scenario clinical simulator adapter + 3-second automated background stream."""

import asyncio
import contextlib
import math
import random
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.core.logging import get_logger
from app.models import Device, MonitoringSession, SensorReading
from app.models.base import now_mysql_naive
from app.schemas.common import DataSource
from app.schemas.telemetry import (
    SimulatorInjectRequest,
    SimulatorStreamStatusResponse,
    TelemetryIngestResponse,
)
from app.services.telemetry.parser import (
    conductivity_to_humidity,
    encode_hex20_frame,
    physical_to_raw_signals,
)
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope

logger = get_logger(__name__)

# Canonical 4 clinical scenarios (plus frontend alias mapping).
SCENARIO_ALIASES: dict[str, str] = {
    "NORMAL_HEALING": "NORMAL_HEALING",
    "BACTERIAL_INFECTION": "BACTERIAL_INFECTION",
    "MRSA_INFECTION": "BACTERIAL_INFECTION",
    "HYPERGLYCEMIA_STRESS": "HYPERGLYCEMIA_STRESS",
    "DIABETIC_OXIDATIVE": "HYPERGLYCEMIA_STRESS",
    "PATCH_THERAPY_RESPONSE": "PATCH_THERAPY_RESPONSE",
    "LACS_THERAPY_RESPONSE": "PATCH_THERAPY_RESPONSE",
}

SCENARIO_PROFILES: dict[str, dict[str, float]] = {
    "NORMAL_HEALING": {
        "ph": 6.72,
        "ros": 32.0,
        "glucose": 5.6,
        "temp": 36.45,
        "humidity": round(conductivity_to_humidity(5.8), 1),
        "conductivity": 5.8,
    },
    "BACTERIAL_INFECTION": {
        "ph": 8.28,
        "ros": 420.0,
        "glucose": 9.8,
        "temp": 38.45,
        "humidity": round(conductivity_to_humidity(15.8), 1),
        "conductivity": 15.8,
    },
    "HYPERGLYCEMIA_STRESS": {
        "ph": 7.68,
        "ros": 265.0,
        "glucose": 18.4,
        "temp": 37.65,
        "humidity": round(conductivity_to_humidity(11.4), 1),
        "conductivity": 11.4,
    },
    "PATCH_THERAPY_RESPONSE": {
        "ph": 7.05,
        "ros": 95.0,
        "glucose": 7.2,
        "temp": 36.85,
        "humidity": round(conductivity_to_humidity(7.1), 1),
        "conductivity": 7.1,
    },
}


@dataclass(slots=True)
class _StreamEntry:
    device_uid: str
    scenario: str
    interval_seconds: float
    task: asyncio.Task[None]


class SimulatorAdapter:
    """Generates Schematic V1.0 20B Hex CRC-16 frames and manages background 3s streaming."""

    def __init__(self, pipeline: TelemetryPipeline) -> None:
        self._pipeline = pipeline
        self._streams: dict[str, _StreamEntry] = {}
        self._rng = random.Random(2026)

    async def _resolve_device_uid(
        self,
        session: AsyncSession,
        device_uid: str | None,
        wound_id: int | None,
    ) -> tuple[str, int]:
        """Resolve `(device_uid, active_session_id)` by device_uid, wound_id, or first ACTIVE."""
        if device_uid:
            device = await session.scalar(select(Device).where(Device.device_uid == device_uid))
            if device is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Device '{device_uid}' not found",
                )
            active = await session.scalar(
                select(MonitoringSession)
                .where(
                    MonitoringSession.device_id == device.id,
                    MonitoringSession.status == "ACTIVE",
                )
                .limit(1)
            )
            if active is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Device '{device_uid}' has no ACTIVE session",
                )
            return device.device_uid, active.id

        stmt = select(MonitoringSession).where(MonitoringSession.status == "ACTIVE")
        if wound_id is not None:
            stmt = stmt.where(MonitoringSession.wound_id == wound_id)
        active = await session.scalar(stmt.order_by(MonitoringSession.id).limit(1))
        if active is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No ACTIVE monitoring session available for simulator injection",
            )
        device = await session.scalar(select(Device).where(Device.id == active.device_id))
        if device is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")
        return device.device_uid, active.id

    async def _next_seq_no(self, session: AsyncSession, session_id: int) -> int:
        last_seq = await session.scalar(
            select(SensorReading.seq_no)
            .where(
                SensorReading.session_id == session_id,
                SensorReading.source_stream == "SIMULATOR",
            )
            .order_by(desc(SensorReading.seq_epoch), desc(SensorReading.id))
            .limit(1)
        )
        return (int(last_seq) + 1) & 0xFFFF if last_seq is not None else 1

    async def inject_once(
        self,
        session: AsyncSession,
        req: SimulatorInjectRequest,
        *,
        add_jitter: bool = True,
        expected_session_id: int | None = None,
        captured_at: datetime | None = None,
    ) -> TelemetryIngestResponse:
        """Encode a simulated 20B Hex frame and feed it through TelemetryPipeline."""
        custom = req.custom_metrics or {}
        if not all(math.isfinite(value) for value in custom.values()):
            raise HTTPException(status_code=422, detail="仿真指标必须为有限数值")

        canonical = SCENARIO_ALIASES.get(req.scenario, "NORMAL_HEALING")
        profile = dict(SCENARIO_PROFILES[canonical])
        if add_jitter and not req.custom_metrics:
            profile["ph"] += self._rng.uniform(-0.06, 0.06)
            profile["ros"] = max(5.0, profile["ros"] + self._rng.uniform(-12.0, 12.0))
            profile["glucose"] = max(2.0, profile["glucose"] + self._rng.uniform(-0.25, 0.25))
            profile["temp"] += self._rng.uniform(-0.08, 0.08)
            profile["conductivity"] = max(
                0.8, profile["conductivity"] + self._rng.uniform(-0.2, 0.2)
            )

            profile["humidity"] = round(conductivity_to_humidity(profile["conductivity"]), 1)

        profile.update(custom)
        control = req.ide_control or "conductivity"
        cond = custom.get("conductivity")
        hum = custom.get("humidity")
        try:
            if cond is None and hum is None:
                cond = profile["conductivity"]
                control = "conductivity"
            elif cond is None:
                control = "humidity"
            elif hum is None:
                control = "conductivity"
            elif req.ide_control is None and abs(conductivity_to_humidity(cond) - hum) > 2.5:
                raise HTTPException(
                    status_code=422,
                    detail="IDE 叉指电极为单通道，湿润度与电导率物理耦合。"
                    "请单传其一、保持耦合或指定 ide_control。",
                )

            raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
                ph_value=profile["ph"],
                ros_umol=profile["ros"],
                glucose_mmol=profile["glucose"],
                conductivity_ms=cond,
                humidity_pct=hum,
                ide_control=control,
            )
            if not all(math.isfinite(v) for v in (raw_ph, raw_glu, raw_ros, profile["temp"] * 100)):
                raise ValueError("仿真指标超出可换算范围")
        except (ValueError, ArithmeticError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        device_uid, active_session_id = await self._resolve_device_uid(
            session, req.device_uid, req.wound_id
        )
        if expected_session_id is not None and active_session_id != expected_session_id:
            raise HTTPException(409, "模拟会话已变更")
        seq_no = await self._next_seq_no(session, active_session_id)

        battery_pct = 89
        battery_mv = 4040
        mux_health = {"glucose": "OK", "ros": "OK", "ph": "OK", "ide": "OK"}

        if req.inject_suspect:
            battery_pct = 11
            battery_mv = 3390
            mux_health["ros"] = "HIGH_Z"

        if req.inject_invalid:
            mux_health["ph"] = "OPEN"
            raw_ide = 62000.0

        raw_hex = encode_hex20_frame(
            seq_no=seq_no,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=raw_ide,
            temp_c=profile["temp"],
            battery_pct=battery_pct,
            battery_mv=battery_mv,
            charging_state="DISCHARGING",
            mux_channel_health=mux_health,
            corrupt_crc=req.inject_bad_crc,
        )

        now = now_mysql_naive()
        envelope = RawTelemetryEnvelope(
            device_uid=device_uid,
            data_source=DataSource.SIMULATOR,
            payload_format="hex20",
            raw_hex=raw_hex,
            session_id=active_session_id,
            captured_at=captured_at or now,
            received_at=now,
        )
        return await self._pipeline.ingest(session, envelope)

    def is_streaming(self, device_uid: str) -> bool:
        """Whether the 3-second high-frequency simulator stream is active."""
        entry = self._streams.get(device_uid)
        return bool(entry is not None and not entry.task.done())

    def active_device_uids(self) -> list[str]:
        """Return devices currently producing high-frequency simulated frames."""
        return [uid for uid in self._streams if self.is_streaming(uid)]

    def evolved_metrics(
        self,
        previous: dict[str, float] | None,
        *,
        scenario: str,
        stage: str,
        now: datetime,
        wound_id: int,
    ) -> dict[str, float]:
        """Smooth, stage-aware low-frequency evolution from the last valid sample.

        Mean reversion preserves the scenario phenotype, tiny deterministic rhythms
        avoid a dead-flat series, and IDE humidity is physically coupled from
        conductivity rather than independently invented.
        """
        canonical = SCENARIO_ALIASES.get(scenario, "NORMAL_HEALING")
        target = dict(SCENARIO_PROFILES[canonical])
        if stage in {"PROLIFERATION", "REMODELING"}:
            normal = SCENARIO_PROFILES["NORMAL_HEALING"]
            blend = 0.2 if stage == "PROLIFERATION" else 0.35
            for key in ("ph", "ros", "glucose", "temp", "conductivity"):
                target[key] = target[key] + (normal[key] - target[key]) * blend
        phase = now.timestamp() / 3600.0 + wound_id * 0.77
        amplitudes = {
            "ph": 0.025,
            "ros": max(1.5, target["ros"] * 0.025),
            "glucose": 0.12,
            "temp": 0.04,
            "conductivity": 0.08,
        }
        source = previous or target
        values: dict[str, float] = {}
        for index, key in enumerate(("ph", "ros", "glucose", "temp", "conductivity")):
            anchor = float(source.get(key, target[key]))
            tremor = amplitudes[key] * math.sin(phase * 2.0 + index * 0.9)
            values[key] = anchor + (target[key] - anchor) * 0.18 + tremor
        values["humidity"] = round(conductivity_to_humidity(values["conductivity"]), 1)
        return values

    async def start_stream(
        self,
        db: DatabaseManager,
        session: AsyncSession,
        *,
        device_uid: str | None,
        wound_id: int | None,
        scenario: str,
        interval_seconds: float = 3.0,
    ) -> SimulatorStreamStatusResponse:
        """Start (or restart) a background streaming loop for a target device."""
        resolved_uid, _ = await self._resolve_device_uid(session, device_uid, wound_id)
        await self.stop_stream(resolved_uid)

        canonical = SCENARIO_ALIASES.get(scenario, "NORMAL_HEALING")

        async def _loop() -> None:
            logger.info(
                "simulator_stream_started",
                device_uid=resolved_uid,
                scenario=canonical,
                interval_seconds=interval_seconds,
            )
            try:
                while True:
                    async with db.sessionmaker() as loop_session:
                        try:
                            await self.inject_once(
                                loop_session,
                                SimulatorInjectRequest(
                                    device_uid=resolved_uid,
                                    scenario=canonical,  # type: ignore[arg-type]
                                ),
                                add_jitter=True,
                            )
                        except Exception as exc:
                            logger.warning(
                                "simulator_stream_tick_failed",
                                device_uid=resolved_uid,
                                error=str(exc),
                            )
                    await asyncio.sleep(interval_seconds)
            except asyncio.CancelledError:
                logger.info("simulator_stream_cancelled", device_uid=resolved_uid)
                raise

        task = asyncio.create_task(_loop(), name=f"sim-stream-{resolved_uid}")
        self._streams[resolved_uid] = _StreamEntry(
            device_uid=resolved_uid,
            scenario=canonical,
            interval_seconds=interval_seconds,
            task=task,
        )
        return self.status()

    async def stop_stream(self, device_uid: str | None = None) -> SimulatorStreamStatusResponse:
        """Stop a specific device's stream or all active simulator streams."""
        targets = (
            [device_uid]
            if device_uid and device_uid in self._streams
            else ([] if device_uid else list(self._streams.keys()))
        )
        for uid in targets:
            entry = self._streams.pop(uid, None)
            if entry is not None:
                entry.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await entry.task
        return self.status()

    async def shutdown_all(self) -> None:
        """Gracefully cancel all background simulator streams during lifespan shutdown."""
        await self.stop_stream(None)

    def status(self) -> SimulatorStreamStatusResponse:
        """Return active simulator stream snapshot."""
        active_uids = list(self._streams.keys())
        first = next(iter(self._streams.values()), None)
        return SimulatorStreamStatusResponse(
            running=bool(active_uids),
            active_devices=active_uids,
            scenario=first.scenario if first else None,
            interval_seconds=first.interval_seconds if first else 3.0,
        )
