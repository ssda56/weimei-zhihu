"""Session ownership verification and idempotent (session_id, seq_no) deduplication validator."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Device, MonitoringSession, SensorReading, Wound
from app.models.base import now_mysql_naive
from app.schemas.telemetry import normalize_to_naive_utc
from app.services.telemetry.schemas import ParsedFrame

logger = get_logger(__name__)

# Permitted edge-to-server clock drift tolerance for session window attribution.
CLOCK_SKEW_SECONDS = 5


@dataclass(slots=True)
class ValidationResult:
    """Outcome of session binding, backfill attribution, and idempotency check."""

    device: Device
    monitoring_session: MonitoringSession
    wound: Wound
    is_duplicate: bool = False
    existing_reading: SensorReading | None = None
    is_historical_backfill: bool = False


def _within_session_window(
    captured_at: datetime,
    monitoring_session: MonitoringSession,
    received_at: datetime,
    skew: timedelta,
) -> bool:
    """Check `captured_at` falls in `[started_at - skew, (ended_at or received_at) + skew]`."""
    lower = monitoring_session.started_at - skew
    upper = (monitoring_session.ended_at or received_at) + skew
    return lower <= captured_at <= upper


async def validate_and_deduplicate(
    session: AsyncSession,
    frame: ParsedFrame,
    *,
    received_at: datetime | None = None,
) -> ValidationResult:
    """Verify session ownership (live or backfill) and deduplicate `(session_id, seq_no)`."""
    device = await session.scalar(select(Device).where(Device.device_uid == frame.device_uid))
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device '{frame.device_uid}' not registered",
        )

    effective_received_at = normalize_to_naive_utc(received_at) or now_mysql_naive()
    captured_at = normalize_to_naive_utc(frame.captured_at)
    skew = timedelta(seconds=CLOCK_SKEW_SECONDS)

    monitoring_session: MonitoringSession | None = None
    is_historical_backfill = False

    if frame.session_id is not None:
        # Branch A: Explicit session_id provided by edge/gateway.
        monitoring_session = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == frame.session_id)
        )
        if monitoring_session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitoring session {frame.session_id} not found",
            )
        if monitoring_session.device_id != device.id:
            logger.warning(
                "telemetry_session_device_mismatch",
                device_uid=frame.device_uid,
                device_id=device.id,
                requested_session_id=monitoring_session.id,
                session_device_id=monitoring_session.device_id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Monitoring session {monitoring_session.id} does not belong to "
                    f"device '{frame.device_uid}'"
                ),
            )
        if captured_at is not None and not _within_session_window(
            captured_at, monitoring_session, effective_received_at, skew
        ):
            logger.warning(
                "telemetry_captured_at_out_of_window",
                device_uid=frame.device_uid,
                session_id=monitoring_session.id,
                captured_at=captured_at.isoformat(),
                started_at=monitoring_session.started_at.isoformat(),
                ended_at=(
                    monitoring_session.ended_at.isoformat()
                    if monitoring_session.ended_at is not None
                    else None
                ),
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"captured_at '{captured_at.isoformat()}' is outside monitoring session "
                    f"{monitoring_session.id} time window"
                ),
            )
        is_historical_backfill = monitoring_session.status != "ACTIVE"
    else:
        active_session = await session.scalar(
            select(MonitoringSession)
            .where(
                MonitoringSession.device_id == device.id,
                MonitoringSession.status == "ACTIVE",
            )
            .limit(1)
        )
        needs_historical_lookup = captured_at is not None and (
            active_session is None or captured_at < active_session.started_at - skew
        )

        if needs_historical_lookup:
            # Branch B: Offline backfill without explicit session_id (Fail-Closed).
            assert captured_at is not None
            device_sessions = list(
                (
                    await session.scalars(
                        select(MonitoringSession)
                        .where(MonitoringSession.device_id == device.id)
                        .order_by(MonitoringSession.started_at.asc(), MonitoringSession.id.asc())
                    )
                ).all()
            )
            matched = [
                cand
                for cand in device_sessions
                if _within_session_window(captured_at, cand, effective_received_at, skew)
            ]
            if len(matched) == 1 and matched[0].status == "CLOSED":
                monitoring_session = matched[0]
                is_historical_backfill = True
            else:
                logger.warning(
                    "telemetry_backfill_session_ambiguous",
                    device_uid=frame.device_uid,
                    device_id=device.id,
                    captured_at=captured_at.isoformat(),
                    match_count=len(matched),
                    candidate_session_ids=[cand.id for cand in matched],
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="离线补传帧无法唯一确定所属监测会话，已拦截",
                )
        else:
            # Branch C: Standard real-time telemetry bound to current ACTIVE session.
            if active_session is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Device '{frame.device_uid}' has no ACTIVE monitoring session",
                )
            monitoring_session = active_session
            is_historical_backfill = False

    wound = await session.scalar(select(Wound).where(Wound.id == monitoring_session.wound_id))
    if wound is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Monitoring session references missing wound",
        )

    existing = await session.scalar(
        select(SensorReading).where(
            SensorReading.session_id == monitoring_session.id,
            SensorReading.seq_no == frame.seq_no,
        )
    )
    if existing is not None:
        return ValidationResult(
            device=device,
            monitoring_session=monitoring_session,
            wound=wound,
            is_duplicate=True,
            existing_reading=existing,
            is_historical_backfill=is_historical_backfill,
        )

    return ValidationResult(
        device=device,
        monitoring_session=monitoring_session,
        wound=wound,
        is_duplicate=False,
        existing_reading=None,
        is_historical_backfill=is_historical_backfill,
    )
