"""Immutable `t_sensor_reading` persistence and monotonic `t_device` hardware snapshot update."""

import json

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Device, MonitoringSession, SensorReading
from app.services.telemetry.schemas import NormalizedReading, ParsedFrame


async def persist_reading(
    session: AsyncSession,
    normalized: NormalizedReading,
    device: Device,
    frame: ParsedFrame,
    *,
    update_device_state: bool = True,
) -> SensorReading:
    """Immutably insert a new `SensorReading` row and monotonically refresh `t_device` snapshot.

    `Device.last_seen_at` represents the latest persisted observation capture time for this device,
    coupled with its battery and MUX health snapshot; older/out-of-order frames never regress it.
    """
    should_update_device = False
    if update_device_state:
        latest_stream_recorded_at = await session.scalar(
            select(func.max(SensorReading.recorded_at))
            .join(MonitoringSession, SensorReading.session_id == MonitoringSession.id)
            .where(
                MonitoringSession.device_id == device.id,
                SensorReading.source_stream == normalized.source_stream,
            )
        )
        if normalized.source_stream == "CLINICAL":
            # Clinical telemetry is authoritative even if a simulator frame previously
            # touched the shared device snapshot with a later (non-clinical) timestamp.
            should_update_device = (
                latest_stream_recorded_at is None
                or normalized.recorded_at >= latest_stream_recorded_at
            )
        else:
            not_older_than_device = (
                device.last_seen_at is None or normalized.recorded_at >= device.last_seen_at
            )
            not_older_than_readings = (
                latest_stream_recorded_at is None
                or normalized.recorded_at >= latest_stream_recorded_at
            )
            should_update_device = not_older_than_device and not_older_than_readings

    metric_quality_payload = {k: v.value for k, v in normalized.metric_quality.items()}
    reading = SensorReading(
        session_id=normalized.session_id,
        seq_epoch=normalized.seq_epoch,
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
        source_stream=normalized.source_stream,
        calibration_version=normalized.calibration_version,
        quality_status=normalized.quality_status.value,
        metric_quality_json=json.dumps(metric_quality_payload, ensure_ascii=False),
        quality_flags_json=json.dumps(normalized.quality_flags, ensure_ascii=False),
    )
    session.add(reading)

    if should_update_device:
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
