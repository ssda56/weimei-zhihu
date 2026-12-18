"""Pydantic v2 API schemas for telemetry ingestion, readings, simulator, SOS & alerts."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import DataSource, QualityStatus


def normalize_to_naive_utc(value: datetime | None) -> datetime | None:
    """Convert timezone-aware datetimes to naive UTC; leave naive datetimes unchanged."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


SimulatorScenarioLiteral = Literal[
    "NORMAL_HEALING",
    "BACTERIAL_INFECTION",
    "HYPERGLYCEMIA_STRESS",
    "PATCH_THERAPY_RESPONSE",
    # Aliases used in frontend types.ts
    "MRSA_INFECTION",
    "DIABETIC_OXIDATIVE",
    "LACS_THERAPY_RESPONSE",
]


class TelemetryIngestRequest(BaseModel):
    """Unified REST ingest payload supporting 20B Hex CRC-16 frames or JSON."""

    device_uid: str = Field(min_length=2, max_length=64)
    data_source: DataSource = DataSource.HARDWARE_WIFI
    payload_format: Literal["hex20", "json"] = "json"
    raw_hex: str | None = None
    raw_json: dict[str, Any] | None = None
    session_id: int | None = Field(default=None, ge=1)
    captured_at: datetime | None = None
    received_at: datetime | None = None

    @field_validator("captured_at", "received_at", mode="after")
    @classmethod
    def _normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return normalize_to_naive_utc(value)


class KineticsResponse(BaseModel):
    """Versioned LACS/ZFMs kinetics assessment linked to a reading."""

    id: int
    reading_id: int
    session_id: int
    model_version: str
    lacs_release_rate_pct: float
    zfms_pod_activity: float
    zfms_sod_activity: float
    wound_stage: str
    risk_score: int
    assessed_at: datetime


class SensorReadingResponse(BaseModel):
    """Serialized immutable telemetry reading with optional linked kinetics."""

    id: int
    session_id: int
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
    data_source: str
    calibration_version: str
    quality_status: str
    metric_quality: dict[str, str] = Field(default_factory=dict)
    quality_flags: list[str] = Field(default_factory=list)
    kinetics: KineticsResponse | None = None


class TelemetryIngestResponse(BaseModel):
    """Pipeline outcome returned by /telemetry/ingest and /simulator/inject."""

    accepted: bool = True
    deduplicated: bool = False
    reading_id: int
    session_id: int
    seq_no: int
    quality_status: QualityStatus
    raw_hex_frame: str = ""
    reading: SensorReadingResponse | None = None
    kinetics: KineticsResponse | None = None
    alerts_triggered: int = 0


class SimulatorInjectRequest(BaseModel):
    """One-shot ESP32-S3 simulator injection (4 scenarios, custom sliders, or fault injection)."""

    device_uid: str | None = None
    wound_id: int | None = None
    scenario: SimulatorScenarioLiteral = "NORMAL_HEALING"
    custom_metrics: dict[str, float] | None = None
    ide_control: Literal["conductivity", "humidity"] | None = None
    inject_suspect: bool = False
    inject_invalid: bool = False
    inject_bad_crc: bool = False

    @field_validator("custom_metrics", mode="before")
    @classmethod
    def _numeric_metrics(cls, value: Any) -> Any:
        if isinstance(value, dict) and any(type(v) not in (int, float) for v in value.values()):
            raise ValueError("Custom metrics must be numeric")
        return value


class SimulatorStreamRequest(BaseModel):
    """Start or stop background 3-second automated telemetry streaming."""

    action: Literal["start", "stop"]
    device_uid: str | None = None
    wound_id: int | None = None
    scenario: SimulatorScenarioLiteral = "NORMAL_HEALING"
    interval_seconds: float = Field(default=3.0, ge=0.5, le=30.0)


class SimulatorStreamStatusResponse(BaseModel):
    """Current background simulator stream state."""

    running: bool
    active_devices: list[str] = Field(default_factory=list)
    scenario: str | None = None
    interval_seconds: float = 3.0


class SosCreateRequest(BaseModel):
    """Patient or clinician emergency SOS payload."""

    symptom_tags: list[str] = Field(default_factory=list, max_length=30)
    note: str = Field(default="", max_length=2000)


class AlertUpdateRequest(BaseModel):
    """Clinician alert acknowledgement or resolution payload."""

    status: Literal["ACKNOWLEDGED", "RESOLVED"]
    note: str = ""


class AlertResponse(BaseModel):
    """Serialized threshold, device quality, or patient SOS alert."""

    id: int
    wound_id: int
    patient_id: int
    patient_name: str
    patient_code: str
    wound_site: str
    session_id: int
    reading_id: int | None = None
    alert_type: str
    severity: str
    metric_name: str
    metric_value: str
    threshold_desc: str
    title: str
    recommendation: str
    status: str
    data_source: str = "SIMULATOR"
    is_simulated: bool = False
    acknowledged_by_user_id: int | None = None
    acknowledged_by_name: str | None = None
    acknowledged_at: datetime | None = None
    created_at: datetime
    resolved_at: datetime | None = None
