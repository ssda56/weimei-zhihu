"""Pydantic v2 schemas for patients, wounds, measurements, care events & sessions."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.base import to_mysql_naive

WoundTypeLiteral = Literal["DIABETIC_FOOT", "POST_OP_SSI", "PRESSURE_ULCER", "DRUG_RESISTANT"]
WoundStageLiteral = Literal["INFECTION", "INFLAMMATION", "PROLIFERATION", "REMODELING"]
CareModeLiteral = Literal["CLINICAL", "HOME_CARE"]
ExudateLevelLiteral = Literal["LOW", "MODERATE", "HIGH"]
CareEventTypeLiteral = Literal[
    "DEBRIDEMENT",
    "PATCH_CHANGE",
    "MEDICATION",
    "DOCTOR_ORDER",
    "PATIENT_SYMPTOM",
    "SOS_RESPONSE",
]
MeasurementSourceLiteral = Literal["CLINICIAN_ENTRY", "SIMULATOR"]
SessionEndReasonLiteral = Literal["PATCH_CHANGE", "HEALED", "DEVICE_SWAP"]


class PatientCreateRequest(BaseModel):
    """Create a new patient profile (DOCTOR only)."""

    patient_code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    age: int = Field(ge=0, le=130)
    gender: str = Field(min_length=1, max_length=16)
    ward: str = Field(min_length=1, max_length=64)
    baseline_glucose: float = Field(default=6.2, ge=1.0, le=40.0)
    attending_doctor: str = Field(min_length=1, max_length=64)
    care_mode: CareModeLiteral = "CLINICAL"
    status: str = Field(default="ACTIVE", max_length=24)
    notes: str = ""


class WoundCreateRequest(BaseModel):
    """Create a new wound under a patient (DOCTOR only)."""

    wound_code: str = Field(min_length=2, max_length=32)
    wound_type: WoundTypeLiteral
    wound_site: str = Field(min_length=1, max_length=128)
    initial_area_cm2: float = Field(default=6.5, gt=0.0, le=500.0)
    current_stage: WoundStageLiteral = "INFLAMMATION"
    next_dressing_due_at: datetime | None = None
    onset_date: datetime | None = None
    notes: str = ""

    @field_validator("next_dressing_due_at", "onset_date")
    @classmethod
    def _normalize_time(cls, value: datetime | None) -> datetime | None:
        return to_mysql_naive(value)


class WoundMeasurementCreateRequest(BaseModel):
    """Record a macroscopic wound measurement follow-up (DOCTOR only)."""

    measured_at: datetime | None = None
    area_cm2: float = Field(ge=0.0, le=500.0)
    depth_mm: float = Field(default=2.0, ge=0.0, le=100.0)
    exudate_level: ExudateLevelLiteral = "MODERATE"
    granulation_pct: float = Field(default=30.0, ge=0.0, le=100.0)
    stage_label: WoundStageLiteral = "INFLAMMATION"
    data_source: MeasurementSourceLiteral = "CLINICIAN_ENTRY"
    notes: str = ""

    @field_validator("measured_at")
    @classmethod
    def _normalize_time(cls, value: datetime | None) -> datetime | None:
        return to_mysql_naive(value)


class WoundMeasurementResponse(BaseModel):
    """Serialized wound follow-up measurement."""

    id: int
    wound_id: int
    measured_at: datetime
    area_cm2: float
    depth_mm: float
    exudate_level: str
    granulation_pct: float
    stage_label: str
    data_source: str
    recorded_by_user_id: int | None = None
    recorded_by_name: str = ""
    notes: str = ""


class CareEventCreateRequest(BaseModel):
    """Record a care intervention event or patient-reported symptom."""

    event_type: CareEventTypeLiteral
    title: str = Field(min_length=1, max_length=128)
    detail: str = ""
    occurred_at: datetime | None = None
    session_id: int | None = None

    @field_validator("occurred_at")
    @classmethod
    def _normalize_time(cls, value: datetime | None) -> datetime | None:
        return to_mysql_naive(value)


class CareEventResponse(BaseModel):
    """Serialized nursing/intervention or patient symptom event."""

    id: int
    wound_id: int
    session_id: int | None = None
    operator_user_id: int | None = None
    operator_name: str = ""
    operator_role: str = "DOCTOR"
    event_type: str
    title: str
    detail: str
    occurred_at: datetime


class DeviceResponse(BaseModel):
    """ESP32-S3 + AD5940 reusable mainboard status."""

    id: int
    device_uid: str
    firmware_version: str
    comm_mode: str
    battery_pct: int
    battery_mv: int
    charging_state: str
    mux_channel_health: dict[str, str] = Field(default_factory=dict)
    sleep_duty_cycle: str
    parylene_status: str
    last_seen_at: datetime
    is_online: bool
    active_session_id: int | None = None
    active_wound_id: int | None = None


class PatchResponse(BaseModel):
    """Disposable MXene/ZFMs/LACS smart patch inventory record."""

    id: int
    patch_sn: str
    batch_no: str
    patch_model: str
    lacs_grafting_pct: float
    zfms_loading_ug_ml: float
    shelf_life_hours: int
    status: str
    manufactured_at: datetime
    expires_at: datetime | None = None


class MonitoringSessionCreateRequest(BaseModel):
    """Open a new ternary monitoring session (Wound + Device + Patch)."""

    wound_id: int
    device_id: int
    patch_id: int
    end_reason: SessionEndReasonLiteral = "PATCH_CHANGE"
    detail: str = ""


PatchLifecycleStatus = Literal["NORMAL", "EXPIRING_SOON", "CRITICAL", "EXPIRED"]


class PatchLifecycle(BaseModel):
    effective_used_seconds: int = 0
    remaining_seconds: int = 259200
    patch_lifecycle_status: PatchLifecycleStatus = "NORMAL"


class MonitoringSessionResponse(PatchLifecycle):
    """Serialized ternary monitoring session."""

    id: int
    wound_id: int
    device_id: int
    patch_id: int
    device_uid: str | None = None
    patch_sn: str | None = None
    status: str
    started_at: datetime
    ended_at: datetime | None = None
    end_reason: str | None = None
    cumulative_lacs_release_pct: float = 0.0
    is_simulated: bool = False
    shelf_life_hours: int = 72
    server_time: datetime | None = None
    closed_session_ids: list[int] = Field(default_factory=list)
    patch_change_event_id: int | None = None


class LatestReadingSummary(BaseModel):
    """Compact latest valid telemetry snapshot embedded in patient/wound overview."""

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
    data_source: str
    calibration_version: str
    quality_status: str
    metric_quality: dict[str, str] = Field(default_factory=dict)
    quality_flags: list[str] = Field(default_factory=list)


class LatestKineticsSummary(BaseModel):
    """Compact latest versioned LACS/ZFMs kinetics assessment summary."""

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


class WoundSummaryResponse(BaseModel):
    """Wound record enriched with active session, latest valid reading & kinetics."""

    id: int
    patient_id: int
    wound_code: str
    wound_type: str
    wound_site: str
    initial_area_cm2: float
    current_stage: str
    next_dressing_due_at: datetime | None = None
    status: str
    onset_date: datetime
    notes: str
    active_session: MonitoringSessionResponse | None = None
    latest_valid_reading: LatestReadingSummary | None = None
    latest_kinetics: LatestKineticsSummary | None = None
    latest_measurement: WoundMeasurementResponse | None = None
    open_alert_count: int = 0
    today_valid_coverage_pct: float = 0.0


class PatientWithWoundsResponse(BaseModel):
    """Patient master profile with nested wound summaries."""

    id: int
    patient_code: str
    name: str
    age: int
    gender: str
    ward: str
    baseline_glucose: float
    attending_doctor: str
    care_mode: str
    status: str
    notes: str
    created_at: datetime
    wounds: list[WoundSummaryResponse] = Field(default_factory=list)
