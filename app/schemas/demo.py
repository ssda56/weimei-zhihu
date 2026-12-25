"""Doctor-only demo management contracts."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, StrictBool, model_validator

from app.schemas.clinical import PatchLifecycleStatus


class DemoAIReadiness(BaseModel):
    status: Literal["READY", "PARTIAL", "INSUFFICIENT"]
    label: Literal["已就绪", "部分就绪", "数据不足"]
    recent_24h_valid_count: int
    required_24h_valid_count: int
    latest_valid_reading_at: datetime | None
    measurement_count: int
    required_measurement_count: int
    measurement_span_hours: float
    required_measurement_span_hours: float
    kinetics_available: bool
    forecast_eligible: bool
    forecast_status: str
    missing_items: list[str]
    supported_tasks: list[str]
    limited_tasks: list[str]


class DemoItem(BaseModel):
    patient_id: int
    patient_code: str
    patient_name: str
    wound_id: int
    wound_code: str
    wound_type: str
    device_id: int
    device_uid: str
    session_id: int
    started_at: datetime
    patch_id: int
    patch_sn: str
    shelf_life_hours: int
    effective_used_seconds: int
    remaining_seconds: int
    lifecycle_status: PatchLifecycleStatus
    auto_rotate_enabled: bool
    hold_expired: bool
    next_auto_rotate_at: datetime | None
    rotation_count: int
    last_rotated_at: datetime | None
    default_used_hours: float
    default_scenario: str
    is_simulated: bool = True
    auto_telemetry_enabled: bool
    high_freq_streaming: bool
    last_sampled_at: datetime | None
    next_sample_at: datetime | None
    last_sample_error: str | None
    demo_scenario_mode: Literal["STANDARD", "INSUFFICIENT_DEMO"]
    # Omitted only by internal lifecycle-only snapshots; public overview fills it.
    ai_readiness: DemoAIReadiness | None = None


class DemoLifecycleOverviewResponse(BaseModel):
    global_auto_rotate_enabled: bool
    global_auto_telemetry_enabled: bool
    telemetry_interval_minutes: int
    monitor_running: bool
    monitor_last_error: str | None
    server_time: datetime
    items: list[DemoItem]


class GlobalSettings(BaseModel):
    global_auto_rotate_enabled: StrictBool | None = None
    global_auto_telemetry_enabled: StrictBool | None = None
    telemetry_interval_minutes: int | None = Field(default=None, ge=5, le=180)

    @model_validator(mode="after")
    def at_least_one(self) -> "GlobalSettings":
        if (
            self.global_auto_rotate_enabled is None
            and self.global_auto_telemetry_enabled is None
            and self.telemetry_interval_minutes is None
        ):
            raise ValueError("至少需要设置一项演示设置")
        return self


class PatientSettings(BaseModel):
    auto_rotate_enabled: StrictBool | None = None
    auto_telemetry_enabled: StrictBool | None = None

    @model_validator(mode="after")
    def at_least_one(self) -> "PatientSettings":
        if self.auto_rotate_enabled is None and self.auto_telemetry_enabled is None:
            raise ValueError("至少需要设置一项患者演示设置")
        return self


class InitializeDemo(BaseModel):
    wound_id: int | None = Field(default=None, gt=0, strict=True)
    mode: Literal["STANDARD", "INSUFFICIENT_DEMO"] = "STANDARD"


class DemoProgress(BaseModel):
    used_hours: float = Field(ge=0, le=72, strict=True, allow_inf_nan=False)
    hold_expired: StrictBool | None = None


class DemoReset(BaseModel, extra="forbid"):
    wound_id: int | None = Field(default=None, gt=0, strict=True)
