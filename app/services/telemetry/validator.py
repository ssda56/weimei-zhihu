"""Session ownership, capture windows and generation-aware telemetry deduplication."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Device, MonitoringSession, SensorReading, Wound
from app.models.base import now_mysql_naive, to_mysql_naive
from app.services.data_provenance import telemetry_source_stream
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
    source_stream: str = "CLINICAL",
) -> ValidationResult:
    """Verify live or backfill session ownership and check for replays."""
    device = await session.scalar(select(Device).where(Device.device_uid == frame.device_uid))
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device '{frame.device_uid}' not registered",
        )

    server_now = now_mysql_naive()
    effective_received_at = to_mysql_naive(received_at) or server_now
    captured_at = to_mysql_naive(frame.captured_at)
    skew = timedelta(seconds=CLOCK_SKEW_SECONDS)

    if effective_received_at > server_now + skew:
        raise HTTPException(status_code=409, detail="received_at 接收时间超前服务器时间超过 5 秒")
    if captured_at is not None and captured_at > min(server_now, effective_received_at) + skew:
        raise HTTPException(
            status_code=409, detail="captured_at 采集时间超前服务器或接收时间超过 5 秒"
        )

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

    _, existing = await resolve_epoch_and_duplicate(
        session,
        monitoring_session.id,
        frame,
        captured_at or effective_received_at,
        source_stream,
    )
    return ValidationResult(
        device=device,
        monitoring_session=monitoring_session,
        wound=wound,
        is_duplicate=existing is not None,
        existing_reading=existing,
        is_historical_backfill=is_historical_backfill,
    )


async def resolve_epoch_and_duplicate(
    session: AsyncSession,
    monitoring_session_id: int,
    frame: ParsedFrame,
    effective_recorded_at: datetime,
    source_stream: str = "CLINICAL",
) -> tuple[int, SensorReading | None]:
    """Resolve generation/dedup within one `(session_id, source_stream)` partition."""
    stream = telemetry_source_stream(source_stream)
    readings = select(SensorReading).where(
        SensorReading.session_id == monitoring_session_id,
        SensorReading.source_stream == stream,
    )
    same_seq = readings.where(SensorReading.seq_no == frame.seq_no)
    if frame.boot_epoch is not None:
        existing = await session.scalar(same_seq.where(SensorReading.seq_epoch == frame.boot_epoch))
        return frame.boot_epoch, existing

    latest = await session.scalar(
        readings.order_by(
            SensorReading.seq_epoch.desc(),
            SensorReading.recorded_at.desc(),
            SensorReading.id.desc(),
        ).limit(1)
    )
    if latest is None:
        return 0, None

    epoch = latest.seq_epoch
    existing = None
    # At most one candidate per generation. Prefer exact capture times over near replays.
    replay = None
    for row in await session.scalars(same_seq.order_by(SensorReading.seq_epoch.desc())):
        if row.recorded_at == effective_recorded_at:
            return row.seq_epoch, row
        if (
            replay is None
            and row.raw_hex_frame == frame.raw_hex_frame
            and abs((row.recorded_at - effective_recorded_at).total_seconds()) <= 60
        ):
            replay = row
        if row.seq_epoch == epoch:
            existing = row
    if replay is not None:
        return replay.seq_epoch, replay

    wrap = latest.seq_no >= 65000 and frame.seq_no <= 500
    in_order = effective_recorded_at >= latest.recorded_at
    if existing is None:
        advance = wrap and in_order
    else:
        elapsed = (effective_recorded_at - existing.recorded_at).total_seconds()
        restart = (
            frame.seq_no <= 100
            and latest.seq_no > frame.seq_no + 100
            and in_order
            and (frame.raw_hex_frame != existing.raw_hex_frame or elapsed >= 10)
        )
        advance = elapsed > 0 and (wrap or restart)
    if not advance:
        return epoch, existing
    if epoch == 2147483647:
        raise HTTPException(status_code=409, detail="序列号代次已达上限，请开启新监测会话")
    return epoch + 1, None
