"""Unified hardware & simulator telemetry ingestion pipeline orchestrator."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import (
    Alert,
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patient,
    SensorReading,
    Wound,
)
from app.schemas.common import QualityStatus
from app.schemas.telemetry import (
    AlertResponse,
    KineticsResponse,
    SensorReadingResponse,
    TelemetryIngestResponse,
)
from app.services.alert_service import build_alert_response
from app.services.data_provenance import telemetry_source_stream
from app.services.telemetry.consumers.alert_engine import evaluate_alerts
from app.services.telemetry.consumers.analytics import run_kinetics_assessment
from app.services.telemetry.consumers.broker import TelemetryBroker
from app.services.telemetry.normalizer import (
    DeviceKalmanBank,
    ScalarKalmanState,
    TelemetryNormalizer,
)
from app.services.telemetry.parser import TelemetryParseError, parse_envelope
from app.services.telemetry.persistence import persist_reading
from app.services.telemetry.schemas import RawTelemetryEnvelope
from app.services.telemetry.validator import resolve_epoch_and_duplicate, validate_and_deduplicate

logger = get_logger(__name__)


def reading_to_response(
    reading: SensorReading,
    kinetics: KineticsAssessment | None = None,
) -> SensorReadingResponse:
    """Serialize ORM SensorReading (and optional linked KineticsAssessment) to API contract."""
    try:
        metric_q = json.loads(reading.metric_quality_json)
        if not isinstance(metric_q, dict):
            metric_q = {}
    except (ValueError, TypeError):
        metric_q = {}
    try:
        flags = json.loads(reading.quality_flags_json)
        if not isinstance(flags, list):
            flags = []
    except (ValueError, TypeError):
        flags = []

    kin_resp = (
        KineticsResponse(
            id=kinetics.id,
            reading_id=kinetics.reading_id,
            session_id=kinetics.session_id,
            model_version=kinetics.model_version,
            lacs_release_rate_pct=kinetics.lacs_release_rate_pct,
            zfms_pod_activity=kinetics.zfms_pod_activity,
            zfms_sod_activity=kinetics.zfms_sod_activity,
            wound_stage=kinetics.wound_stage,
            risk_score=kinetics.risk_score,
            assessed_at=kinetics.assessed_at,
        )
        if kinetics is not None
        else None
    )

    return SensorReadingResponse(
        id=reading.id,
        session_id=reading.session_id,
        seq_no=reading.seq_no,
        recorded_at=reading.recorded_at,
        ph_value=reading.ph_value,
        ros_umol=reading.ros_umol,
        glucose_mmol=reading.glucose_mmol,
        temp_c=reading.temp_c,
        humidity_pct=reading.humidity_pct,
        conductivity_ms=reading.conductivity_ms,
        raw_ph_ocp_mv=reading.raw_ph_ocp_mv,
        raw_glucose_na=reading.raw_glucose_na,
        raw_ros_dpv_na=reading.raw_ros_dpv_na,
        raw_ide_impedance_ohm=reading.raw_ide_impedance_ohm,
        raw_hex_frame=reading.raw_hex_frame,
        data_source=reading.data_source,
        calibration_version=reading.calibration_version,
        quality_status=reading.quality_status,
        metric_quality={str(k): str(v) for k, v in metric_q.items()},
        quality_flags=[str(f) for f in flags],
        kinetics=kin_resp,
    )


@dataclass(slots=True)
class _BroadcastPayload:
    patient_id: int
    wound_id: int
    reading_resp: SensorReadingResponse
    alerts: list[AlertResponse]


@dataclass(slots=True)
class _SessionLockEntry:
    lock: asyncio.Lock
    waiters: int = 0


class TelemetryPipeline:
    """Single decoupled gateway: Parse -> Validate/Dedup -> Normalize -> Persist -> 3 Consumers."""

    def __init__(
        self,
        normalizer: TelemetryNormalizer | None = None,
        broker: TelemetryBroker | None = None,
    ) -> None:
        self.normalizer = normalizer or TelemetryNormalizer(DeviceKalmanBank())
        self.broker = broker or TelemetryBroker()
        self._session_locks: dict[int, _SessionLockEntry] = {}
        self._pending_resets: set[int] = set()

    def reset_closed_sessions(self, closed_session_ids: list[int]) -> None:
        """Clear Kalman filter states for closed monitoring sessions safely.

        If a closed session currently has an in-flight ingest holding its per-session lock,
        defer the reset until the lock is released so concurrent consistency is preserved.
        """
        for sid in closed_session_ids:
            entry = self._session_locks.get(sid)
            if entry is not None and entry.waiters > 0:
                self._pending_resets.add(sid)
            else:
                self._pending_resets.discard(sid)
                self.normalizer.kalman_bank.reset_session(sid)

    @asynccontextmanager
    async def _acquire_session_lock(self, session_id: int) -> AsyncIterator[None]:
        """Acquire a per-session async lock with reference-counted automatic cleanup."""
        entry = self._session_locks.get(session_id)
        if entry is None:
            entry = _SessionLockEntry(lock=asyncio.Lock())
            self._session_locks[session_id] = entry
        entry.waiters += 1
        try:
            await entry.lock.acquire()
            try:
                yield
            finally:
                entry.lock.release()
        finally:
            entry.waiters -= 1
            if entry.waiters == 0 and self._session_locks.get(session_id) is entry:
                del self._session_locks[session_id]
                if session_id in self._pending_resets:
                    self._pending_resets.discard(session_id)
                    self.normalizer.kalman_bank.reset_session(session_id)

    @staticmethod
    def _duplicate_response(
        existing: SensorReading,
        *,
        is_historical_backfill: bool,
    ) -> TelemetryIngestResponse:
        logger.info(
            "telemetry_duplicate_dropped",
            session_id=existing.session_id,
            seq_no=existing.seq_no,
            reading_id=existing.id,
            is_historical_backfill=is_historical_backfill,
        )
        return TelemetryIngestResponse(
            accepted=True,
            deduplicated=True,
            reading_id=existing.id,
            session_id=existing.session_id,
            seq_no=existing.seq_no,
            quality_status=QualityStatus(existing.quality_status),
            raw_hex_frame=existing.raw_hex_frame,
            reading=reading_to_response(existing),
            kinetics=None,
            alerts_triggered=0,
        )

    async def ingest(
        self,
        session: AsyncSession,
        envelope: RawTelemetryEnvelope,
    ) -> TelemetryIngestResponse:
        """Process a RawTelemetryEnvelope end-to-end and fan out to consumers."""
        try:
            frame = parse_envelope(envelope)
        except TelemetryParseError as exc:
            logger.warning(
                "telemetry_parse_rejected",
                device_uid=envelope.device_uid,
                payload_format=envelope.payload_format,
                reason=str(exc),
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        source_stream = telemetry_source_stream(envelope.data_source)
        validation = await validate_and_deduplicate(
            session,
            frame,
            received_at=envelope.received_at,
            source_stream=source_stream,
        )
        target_session_id = validation.monitoring_session.id
        target_device_id = validation.device.id
        target_wound_id = validation.wound.id
        is_historical_backfill = validation.is_historical_backfill

        reading: SensorReading | None = None
        kinetics: KineticsAssessment | None = None
        alerts: list[Alert] = []
        alert_responses: list[AlertResponse] = []
        reading_resp: SensorReadingResponse | None = None
        broadcast_payload: _BroadcastPayload | None = None
        committed_cum_release = 0.0
        committed_wound_stage = ""
        is_out_of_order = False
        is_simulator_isolated = False
        effective_is_historical_backfill = is_historical_backfill
        latest_session_recorded_at: datetime | None = None

        async with self._acquire_session_lock(target_session_id):
            # End any read-only snapshot from pre-lock validation so row locks acquire first
            # and InnoDB REPEATABLE READ establishes a fresh snapshot after acquiring locks.
            if (
                session.in_transaction()
                and not session.new
                and not session.dirty
                and not session.deleted
            ):
                await session.rollback()

            use_row_locks = session.get_bind().dialect.name != "sqlite"
            resolved_epoch: int | None = None
            kalman_candidates: dict[str, ScalarKalmanState] = {}

            try:
                # Strict lock order identical to clinical_service.create_monitoring_session:
                # 1) t_wound -> 2) t_device -> 3) t_monitoring_session (deadlock-free on MySQL).
                wound_stmt = select(Wound).where(Wound.id == target_wound_id)
                if use_row_locks:
                    wound_stmt = wound_stmt.with_for_update()
                wound = await session.scalar(wound_stmt)

                device_stmt = select(Device).where(Device.id == target_device_id)
                if use_row_locks:
                    device_stmt = device_stmt.with_for_update()
                device = await session.scalar(device_stmt)

                session_stmt = select(MonitoringSession).where(
                    MonitoringSession.id == target_session_id
                )
                if use_row_locks:
                    session_stmt = session_stmt.with_for_update()
                monitoring_session = await session.scalar(session_stmt)

                if device is None or monitoring_session is None or wound is None:
                    await session.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Target device, monitoring session, or wound no longer exists",
                    )

                effective_is_historical_backfill = (
                    is_historical_backfill or monitoring_session.status != "ACTIVE"
                )

                # Secondary idempotency check AFTER acquiring row locks so concurrent duplicates
                # observe all committed rows before touching Kalman or DB writes.
                effective_recorded_at = frame.captured_at or envelope.received_at
                resolved_epoch, existing_in_lock = await resolve_epoch_and_duplicate(
                    session,
                    target_session_id,
                    frame,
                    effective_recorded_at,
                    source_stream,
                )
                if existing_in_lock is not None:
                    dup_resp = self._duplicate_response(
                        existing_in_lock,
                        is_historical_backfill=effective_is_historical_backfill,
                    )
                    await session.rollback()
                    return dup_resp

                real_reading_exists = await session.scalar(
                    select(SensorReading.id)
                    .where(
                        SensorReading.session_id == target_session_id,
                        SensorReading.source_stream == "CLINICAL",
                    )
                    .limit(1)
                )
                session_has_real_telemetry = real_reading_exists is not None
                is_simulator_isolated = session_has_real_telemetry and source_stream == "SIMULATOR"

                # Ordering is always scoped to the frame's own source stream.  In particular a
                # first clinical frame is compared only with clinical history (never with a
                # later-timestamped simulator frame), so it can never be misclassified as stale.
                latest_stmt = select(func.max(SensorReading.recorded_at)).where(
                    SensorReading.session_id == target_session_id,
                    SensorReading.source_stream == source_stream,
                )
                latest_session_recorded_at = await session.scalar(latest_stmt)
                is_out_of_order = (
                    latest_session_recorded_at is not None
                    and effective_recorded_at < latest_session_recorded_at
                )
                is_live_latest = (
                    (not effective_is_historical_backfill)
                    and (not is_out_of_order)
                    and (not is_simulator_isolated)
                )
                normalized, kalman_candidates = self.normalizer.normalize_with_candidate(
                    device_id=device.id,
                    session_id=target_session_id,
                    frame=frame,
                    envelope=envelope,
                    allow_kalman_update=is_live_latest,
                )

                normalized.seq_epoch = resolved_epoch
                reading = await persist_reading(
                    session,
                    normalized,
                    device,
                    frame,
                    update_device_state=is_live_latest,
                )
                kinetics = await run_kinetics_assessment(
                    session,
                    reading,
                    monitoring_session,
                    wound,
                    update_wound_stage=(
                        monitoring_session.status == "ACTIVE" and not is_simulator_isolated
                    ),
                )
                alerts = (
                    await evaluate_alerts(session, reading, monitoring_session)
                    if is_live_latest
                    else []
                )
                if alerts:
                    patient = await session.get(Patient, wound.patient_id)
                    alert_responses = [
                        build_alert_response(
                            alert,
                            wound=wound,
                            patient=patient,
                            reading_source=reading.data_source,
                        )
                        for alert in alerts
                    ]
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if resolved_epoch is None:
                    raise
                existing_dup = await session.scalar(
                    select(SensorReading).where(
                        SensorReading.session_id == target_session_id,
                        SensorReading.source_stream == source_stream,
                        SensorReading.seq_epoch == resolved_epoch,
                        SensorReading.seq_no == frame.seq_no,
                    )
                )
                if existing_dup is None:
                    raise
                return self._duplicate_response(
                    existing_dup,
                    is_historical_backfill=effective_is_historical_backfill,
                )
            except BaseException:
                # Roll back DB on any failure or task cancellation; row locks are released and
                # candidate Kalman state is discarded so memory stays strictly consistent with DB.
                with contextlib.suppress(Exception):
                    await session.rollback()
                raise

            # Publish Kalman candidates strictly after DB commit succeeds.
            if kalman_candidates:
                self.normalizer.kalman_bank.commit_candidate(
                    target_session_id, kalman_candidates, source_stream
                )

            await session.refresh(reading)
            if kinetics is not None:
                await session.refresh(kinetics)

            committed_cum_release = monitoring_session.cumulative_lacs_release_pct
            committed_wound_stage = wound.current_stage
            reading_resp = reading_to_response(reading, kinetics)
            if is_live_latest:
                broadcast_payload = _BroadcastPayload(
                    patient_id=wound.patient_id,
                    wound_id=wound.id,
                    reading_resp=reading_resp,
                    alerts=alert_responses,
                )

        assert reading is not None and reading_resp is not None

        # Post-commit broadcast runs outside the session lock; failures are logged and never
        # roll back the already-committed DB transaction or published Kalman state.
        if broadcast_payload is not None:
            try:
                await self._broadcast_post_commit(
                    broadcast_payload,
                    cumulative_lacs_release_pct=committed_cum_release,
                    wound_stage=committed_wound_stage,
                )
            except Exception as exc:
                logger.warning(
                    "telemetry_post_commit_broadcast_failed",
                    session_id=target_session_id,
                    reading_id=reading.id,
                    error=str(exc),
                )
        elif is_simulator_isolated:
            logger.info(
                "telemetry_simulator_isolated_in_clinical_session",
                session_id=reading.session_id,
                seq_no=reading.seq_no,
                reading_id=reading.id,
                recorded_at=reading.recorded_at.isoformat(),
            )
        elif is_out_of_order and not effective_is_historical_backfill:
            logger.info(
                "telemetry_out_of_order_backfill_persisted",
                session_id=reading.session_id,
                seq_no=reading.seq_no,
                reading_id=reading.id,
                recorded_at=reading.recorded_at.isoformat(),
                latest_session_recorded_at=(
                    latest_session_recorded_at.isoformat()
                    if latest_session_recorded_at is not None
                    else None
                ),
            )
        else:
            logger.info(
                "telemetry_historical_backfill_persisted",
                session_id=reading.session_id,
                seq_no=reading.seq_no,
                reading_id=reading.id,
                recorded_at=reading.recorded_at.isoformat(),
            )

        return TelemetryIngestResponse(
            accepted=True,
            deduplicated=False,
            reading_id=reading.id,
            session_id=reading.session_id,
            seq_no=reading.seq_no,
            quality_status=QualityStatus(reading.quality_status),
            raw_hex_frame=reading.raw_hex_frame,
            reading=reading_resp,
            kinetics=reading_resp.kinetics,
            alerts_triggered=len(alerts),
        )

    async def _broadcast_post_commit(
        self,
        bundle: _BroadcastPayload,
        *,
        cumulative_lacs_release_pct: float,
        wound_stage: str,
    ) -> None:
        await self.broker.broadcast_event(
            event_type="telemetry",
            patient_id=bundle.patient_id,
            wound_id=bundle.wound_id,
            payload={
                "reading": bundle.reading_resp.model_dump(mode="json"),
                "cumulative_lacs_release_pct": cumulative_lacs_release_pct,
                "wound_stage": wound_stage,
            },
        )
        for alert in bundle.alerts:
            await self.broker.broadcast_event(
                event_type="alert",
                patient_id=bundle.patient_id,
                wound_id=bundle.wound_id,
                payload=alert.model_dump(mode="json"),
            )
