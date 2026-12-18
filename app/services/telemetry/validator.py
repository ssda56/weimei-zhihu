"""Session lookup and idempotent (session_id, seq_no) deduplication validator."""

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Device, MonitoringSession, SensorReading, Wound
from app.services.telemetry.schemas import ParsedFrame


@dataclass(slots=True)
class ValidationResult:
    """Outcome of active session binding and idempotency check."""

    device: Device
    monitoring_session: MonitoringSession
    wound: Wound
    is_duplicate: bool = False
    existing_reading: SensorReading | None = None


async def validate_and_deduplicate(
    session: AsyncSession,
    frame: ParsedFrame,
) -> ValidationResult:
    """Resolve active ternary session for `device_uid` and deduplicate `(session_id, seq_no)`."""
    device = await session.scalar(select(Device).where(Device.device_uid == frame.device_uid))
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device '{frame.device_uid}' not registered",
        )

    monitoring_session = await session.scalar(
        select(MonitoringSession)
        .where(
            MonitoringSession.device_id == device.id,
            MonitoringSession.status == "ACTIVE",
        )
        .limit(1)
    )
    if monitoring_session is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Device '{frame.device_uid}' has no ACTIVE monitoring session",
        )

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
        )

    return ValidationResult(
        device=device,
        monitoring_session=monitoring_session,
        wound=wound,
        is_duplicate=False,
        existing_reading=None,
    )
