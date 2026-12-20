"""Doctor-only demo management contracts."""

from datetime import datetime

from pydantic import BaseModel, Field, StrictBool

from app.schemas.clinical import PatchLifecycleStatus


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


class DemoLifecycleOverviewResponse(BaseModel):
    global_auto_rotate_enabled: bool
    server_time: datetime
    items: list[DemoItem]


class GlobalSettings(BaseModel):
    global_auto_rotate_enabled: StrictBool


class PatientSettings(BaseModel):
    auto_rotate_enabled: StrictBool


class DemoProgress(BaseModel):
    used_hours: float = Field(ge=0, le=72, strict=True, allow_inf_nan=False)
    hold_expired: StrictBool | None = None


class DemoReset(BaseModel, extra="forbid"):
    wound_id: int | None = Field(default=None, gt=0, strict=True)
