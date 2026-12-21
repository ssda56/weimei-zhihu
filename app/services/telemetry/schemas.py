"""Typed internal contracts for the telemetry ingestion pipeline."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.models.base import now_mysql_naive, to_mysql_naive
from app.schemas.common import DataSource, QualityStatus


class RawTelemetryEnvelope(BaseModel):
    """Transport-agnostic envelope produced by HTTP / BLE / MQTT / Simulator adapters."""

    device_uid: str
    data_source: DataSource
    payload_format: Literal["hex20", "json"]
    raw_hex: str | None = None
    raw_json: dict[str, Any] | None = None
    boot_epoch: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    session_id: int | None = None
    captured_at: datetime | None = None
    received_at: datetime = Field(default_factory=now_mysql_naive)

    @field_validator("captured_at", mode="after")
    @classmethod
    def _normalize_captured_at(cls, value: datetime | None) -> datetime | None:
        return to_mysql_naive(value)

    @field_validator("received_at", mode="after")
    @classmethod
    def _normalize_received_at(cls, value: datetime) -> datetime:
        normalized = to_mysql_naive(value)
        assert normalized is not None
        return normalized


class ParsedFrame(BaseModel):
    """Protocol-parsed frame matching Schematic V1.0 (AD5940 + TMUX1108 + OPA377 + MAX17048)."""

    device_uid: str
    seq_no: int
    raw_ph_ocp_mv: float
    raw_glucose_na: float
    raw_ros_dpv_na: float
    raw_ide_impedance_ohm: float
    temp_c: float
    battery_pct: int
    battery_mv: int
    charging_state: Literal["CHARGING", "FULL", "DISCHARGING"]
    mux_channel_health: dict[str, str] = Field(default_factory=dict)
    raw_hex_frame: str = ""
    crc_verified: bool = True
    boot_epoch: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    session_id: int | None = None
    captured_at: datetime | None = None

    @field_validator("captured_at", mode="after")
    @classmethod
    def _normalize_captured_at(cls, value: datetime | None) -> datetime | None:
        return to_mysql_naive(value)


class NormalizedReading(BaseModel):
    """Calibrated, Kalman-filtered, and quality-tagged telemetry ready for persistence."""

    session_id: int
    seq_epoch: int = 0
    seq_no: int
    recorded_at: datetime
    ph_value: float
    ros_umol: float
    glucose_mmol: float
    temp_c: float
    humidity_pct: float
    conductivity_ms: float
    raw_ph_ocp_mv: float
    raw_glucose_na: float
    raw_ros_dpv_na: float
    raw_ide_impedance_ohm: float
    raw_hex_frame: str
    data_source: DataSource
    source_stream: str = "CLINICAL"
    calibration_version: str = "cal-mxene-v1.0"
    quality_status: QualityStatus = QualityStatus.VALID
    metric_quality: dict[str, QualityStatus] = Field(default_factory=dict)
    quality_flags: list[str] = Field(default_factory=list)
