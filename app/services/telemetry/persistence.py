"""Immutable persistence for `t_sensor_reading` and live `t_device` hardware state update."""

import json

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Device, SensorReading
from app.services.telemetry.schemas import NormalizedReading, ParsedFrame


async def persist_reading(
    session: AsyncSession,
    normalized: NormalizedReading,
    device: Device,
    frame: ParsedFrame,
    *,
    update_device_state: bool = True,
) -> SensorReading:
    """Immutably insert a new `SensorReading` row and optionally refresh live `t_device` state."""
    metric_quality_payload = {k: v.value for k, v in normalized.metric_quality.items()}
    reading = SensorReading(
        session_id=normalized.session_id,
        seq_no=normalized.seq_no,
        recorded_at=normalized.recorded_at,
        ph_value=normalized.ph_value,
        ros_umol=normalized.ros_umol,
        glucose_mmol=normalized.glucose_mmol,
        temp_c=normalized.temp_c,
        humidity_pct=normalized.humidity_pct,
        conductivity_ms=normalized.conductivity_ms,
        raw_ph_ocp_mv=normalized.raw_ph_ocp_mv,
        raw_glucose_na=normalized.raw_glucose_na,
        raw_ros_dpv_na=normalized.raw_ros_dpv_na,
        raw_ide_impedance_ohm=normalized.raw_ide_impedance_ohm,
        raw_hex_frame=normalized.raw_hex_frame,
        data_source=normalized.data_source.value,
        calibration_version=normalized.calibration_version,
        quality_status=normalized.quality_status.value,
        metric_quality_json=json.dumps(metric_quality_payload, ensure_ascii=False),
        quality_flags_json=json.dumps(normalized.quality_flags, ensure_ascii=False),
    )
    session.add(reading)

    if update_device_state:
        device.battery_pct = frame.battery_pct
        device.battery_mv = frame.battery_mv
        device.charging_state = frame.charging_state
        if frame.mux_channel_health:
            device.mux_channel_health_json = json.dumps(
                frame.mux_channel_health, ensure_ascii=False
            )
        device.last_seen_at = normalized.recorded_at
        device.is_online = True

    await session.flush()
    return reading
