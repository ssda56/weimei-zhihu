"""Shared Pydantic v2 domain enums and base schemas."""

from enum import StrEnum

from pydantic import BaseModel


class DataSource(StrEnum):
    """Telemetry & measurement provenance."""

    HARDWARE_WIFI = "HARDWARE_WIFI"
    HARDWARE_BLE = "HARDWARE_BLE"
    SIMULATOR = "SIMULATOR"
    MANUAL = "MANUAL"
    CLINICIAN_ENTRY = "CLINICIAN_ENTRY"


class QualityStatus(StrEnum):
    """Per-reading and per-metric data quality status."""

    VALID = "VALID"
    SUSPECT = "SUSPECT"
    INVALID = "INVALID"


class VerificationStatus(StrEnum):
    """6-state AI content consistency verification status (Verify-Before-Emit)."""

    PASSED = "passed"
    PARTIAL = "partial"
    CORRECTED = "corrected"
    FAILED = "failed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    UNVERIFIED = "unverified"


class MetricSpecResponse(BaseModel):
    """Serialized canonical metric specification for frontend/backend alignment."""

    key: str
    label: str
    unit: str
    color: str
    precision: int
    normal_min: float
    normal_max: float
    warning_low: float | None = None
    warning_high: float | None = None
    critical_low: float | None = None
    critical_high: float | None = None
    axis_group: str


class HealthResponse(BaseModel):
    """Service liveness & mode status response."""

    status: str = "ok"
    app_env: str
    db_backend: str
    ai_llm_enabled: bool
    rag_hybrid_enabled: bool
