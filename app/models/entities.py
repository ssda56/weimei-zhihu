"""ORM entities for 微酶智护 (`weimei_db` — 22 canonical clinical, IoT, AI & RAG tables)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    DDL,
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from sqlalchemy.sql.functions import FunctionElement

from app.models.base import AutoBigInt, Base, now_mysql_naive
from app.services.data_provenance import telemetry_source_stream


class User(Base):
    """Clinician (DOCTOR) or patient (PATIENT) account with Argon2id password hash."""

    __tablename__ = "t_user"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # DOCTOR | PATIENT
    linked_patient_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_patient.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)


class Patient(Base):
    """Clinical or home-care patient master profile."""

    __tablename__ = "t_patient"
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    patient_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    age: Mapped[int] = mapped_column(Integer, nullable=False)
    gender: Mapped[str] = mapped_column(String(16), nullable=False)
    ward: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_glucose: Mapped[float] = mapped_column(Float, nullable=False, default=6.2)
    attending_doctor: Mapped[str] = mapped_column(String(64), nullable=False)
    care_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="CLINICAL"
    )  # CLINICAL | HOME_CARE
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_mysql_naive, onupdate=now_mysql_naive
    )

    wounds: Mapped[list["Wound"]] = relationship(
        back_populates="patient", cascade="all, delete-orphan"
    )


class Wound(Base):
    """Primary clinical aggregate root: an individual wound on a patient."""

    __tablename__ = "t_wound"
    __table_args__ = (Index("idx_wound_patient_status", "patient_id", "status"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    patient_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_patient.id", ondelete="CASCADE"), nullable=False
    )
    wound_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    wound_type: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # DIABETIC_FOOT | POST_OP_SSI | PRESSURE_ULCER | DRUG_RESISTANT
    wound_site: Mapped[str] = mapped_column(String(128), nullable=False)
    initial_area_cm2: Mapped[float] = mapped_column(Float, nullable=False, default=6.5)
    current_stage: Mapped[str] = mapped_column(
        String(24), nullable=False, default="INFLAMMATION"
    )  # INFECTION | INFLAMMATION | PROLIFERATION | REMODELING
    next_dressing_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    onset_date: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    patient: Mapped["Patient"] = relationship(back_populates="wounds")
    measurements: Mapped[list["WoundMeasurement"]] = relationship(
        back_populates="wound", cascade="all, delete-orphan"
    )
    care_events: Mapped[list["CareEvent"]] = relationship(
        back_populates="wound", cascade="all, delete-orphan"
    )
    monitoring_sessions: Mapped[list["MonitoringSession"]] = relationship(
        back_populates="wound", cascade="all, delete-orphan"
    )
    ai_reports: Mapped[list["AiReport"]] = relationship(
        back_populates="wound", cascade="all, delete-orphan"
    )


class WoundMeasurement(Base):
    """Macroscopic wound follow-up measurement (area, depth, exudate, granulation)."""

    __tablename__ = "t_wound_measurement"
    __table_args__ = (Index("idx_measurement_wound_time", "wound_id", "measured_at"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    wound_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="CASCADE"), nullable=False
    )
    measured_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    area_cm2: Mapped[float] = mapped_column(Float, nullable=False)
    depth_mm: Mapped[float] = mapped_column(Float, nullable=False, default=2.0)
    exudate_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="MODERATE"
    )  # LOW | MODERATE | HIGH
    granulation_pct: Mapped[float] = mapped_column(Float, nullable=False, default=30.0)
    stage_label: Mapped[str] = mapped_column(String(24), nullable=False, default="INFLAMMATION")
    data_source: Mapped[str] = mapped_column(
        String(24), nullable=False, default="CLINICIAN_ENTRY"
    )  # CLINICIAN_ENTRY | SIMULATOR
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")

    wound: Mapped["Wound"] = relationship(back_populates="measurements")


class Device(Base):
    """Reusable ESP32-S3 + AD5940 + dual TMUX1108 + MAX17048 mainboard (Schematic V1.0)."""

    __tablename__ = "t_device"
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    device_uid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    firmware_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="v2.4.1-MXene"
    )
    comm_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="WIFI_MQTT"
    )  # BLE_5_0 | WIFI_MQTT
    battery_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=92)
    battery_mv: Mapped[int] = mapped_column(Integer, nullable=False, default=4080)
    charging_state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="DISCHARGING"
    )  # CHARGING | FULL | DISCHARGING
    mux_channel_health_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default='{"glucose":"OK","ros":"OK","ph":"OK","ide":"OK"}',
    )
    sleep_duty_cycle: Mapped[str] = mapped_column(
        String(32), nullable=False, default="低功耗休眠 5μA"
    )
    parylene_status: Mapped[str] = mapped_column(String(32), nullable=False, default="IP67 完好")
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_mysql_naive
    )
    is_online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Patch(Base):
    """Disposable MXene + ZFMs + 4% LACS hydrogel smart patch (ISO13485 batch traceable)."""

    __tablename__ = "t_patch"
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    patch_sn: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    batch_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    patch_model: Mapped[str] = mapped_column(
        String(32), nullable=False, default="CHRONIC"
    )  # CHRONIC | POST_OP | DAILY | PEDIATRIC
    lacs_grafting_pct: Mapped[float] = mapped_column(Float, nullable=False, default=4.0)
    zfms_loading_ug_ml: Mapped[float] = mapped_column(Float, nullable=False, default=150.0)
    shelf_life_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=72)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="UNUSED"
    )  # UNUSED | IN_USE | REPLACED | EXPIRED
    manufactured_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_mysql_naive
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


def _default_active_flag(context: Any) -> int | None:
    """Compute `active_flag` (1 for ACTIVE, None otherwise) from INSERT parameters."""
    params = context.get_current_parameters()
    return 1 if params.get("status", "ACTIVE") == "ACTIVE" else None


class MonitoringSession(Base):
    """Ternary association binding a Wound + reusable Device + disposable Patch."""

    __tablename__ = "t_monitoring_session"
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    __table_args__ = (
        Index("idx_session_wound_status", "wound_id", "status"),
        Index("idx_session_device_status", "device_id", "status"),
        UniqueConstraint("wound_id", "active_flag", name="uq_active_session_wound"),
        UniqueConstraint("device_id", "active_flag", name="uq_active_session_device"),
        CheckConstraint(
            "(status = 'ACTIVE' AND active_flag IS NOT NULL AND active_flag = 1) "
            "OR (status <> 'ACTIVE' AND active_flag IS NULL)",
            name="ck_session_active_flag",
        ),
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    wound_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_device.id", ondelete="RESTRICT"), nullable=False
    )
    patch_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_patch.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )  # ACTIVE | CLOSED
    active_flag: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True, default=_default_active_flag
    )  # 1 while ACTIVE, NULL when CLOSED (portable single-ACTIVE unique constraint)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )  # PATCH_CHANGE | HEALED | DEVICE_SWAP
    cumulative_lacs_release_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Persisted O(1) incremental LACS integral cursor (authoritative source stream + last point).
    lacs_integral_source_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="", server_default=""
    )
    lacs_last_assessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lacs_last_assessment_id: Mapped[int | None] = mapped_column(AutoBigInt, nullable=True)
    lacs_last_release_rate_pct: Mapped[float | None] = mapped_column(Float, nullable=True)

    @validates("status")
    def _sync_active_flag(self, _key: str, value: str) -> str:
        """Keep `active_flag` synchronized with `status` for DB unique constraints."""
        self.active_flag = 1 if value == "ACTIVE" else None
        return value

    wound: Mapped["Wound"] = relationship(back_populates="monitoring_sessions")
    device: Mapped["Device"] = relationship()
    patch: Mapped["Patch"] = relationship()
    readings: Mapped[list["SensorReading"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    alerts: Mapped[list["Alert"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class CareEvent(Base):
    """Clinical nursing or patient-reported care intervention event."""

    __tablename__ = "t_care_event"
    __table_args__ = (Index("idx_care_event_wound_time", "wound_id", "occurred_at"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    wound_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_monitoring_session.id", ondelete="SET NULL"), nullable=True
    )
    operator_user_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # DEBRIDEMENT | PATCH_CHANGE | MEDICATION | DOCTOR_ORDER | PATIENT_SYMPTOM | SOS_RESPONSE
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    wound: Mapped["Wound"] = relationship(back_populates="care_events")


class SensorReading(Base):
    """Immutable hardware telemetry fact table (with per-metric quality & provenance)."""

    __tablename__ = "t_sensor_reading"
    __table_args__ = (
        UniqueConstraint(
            "session_id",
            "source_stream",
            "seq_epoch",
            "seq_no",
            name="uk_session_stream_epoch_seq",
        ),
        Index("idx_reading_session_time", "session_id", "recorded_at"),
        Index(
            "idx_reading_session_stream_time",
            "session_id",
            "source_stream",
            "recorded_at",
        ),
        Index("idx_reading_quality_source", "quality_status", "data_source"),
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_monitoring_session.id", ondelete="CASCADE"), nullable=False
    )
    source_stream: Mapped[str] = mapped_column(
        String(16), nullable=False, default="CLINICAL", server_default="CLINICAL"
    )
    seq_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    seq_no: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    # Calibrated & Kalman-filtered physical biomarkers
    ph_value: Mapped[float] = mapped_column(Float, nullable=False)
    ros_umol: Mapped[float] = mapped_column(Float, nullable=False)
    glucose_mmol: Mapped[float] = mapped_column(Float, nullable=False)
    temp_c: Mapped[float] = mapped_column(Float, nullable=False)
    humidity_pct: Mapped[float] = mapped_column(Float, nullable=False)
    conductivity_ms: Mapped[float] = mapped_column(Float, nullable=False)

    # Raw electrochemical signals from AD5940 / OPA377 / NTC
    raw_ph_ocp_mv: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    raw_glucose_na: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    raw_ros_dpv_na: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    raw_ide_impedance_ohm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    raw_hex_frame: Mapped[str] = mapped_column(String(128), nullable=False, default="")

    # Provenance & per-metric data quality (P0 contract completeness)
    data_source: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SIMULATOR"
    )  # HARDWARE_WIFI | HARDWARE_BLE | SIMULATOR | MANUAL
    calibration_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="cal-mxene-v1.0"
    )
    quality_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="VALID"
    )  # VALID | SUSPECT | INVALID
    metric_quality_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=(
            '{"ph":"VALID","ros":"VALID","glucose":"VALID",'
            '"temp":"VALID","humidity":"VALID","conductivity":"VALID"}'
        ),
    )
    quality_flags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    session: Mapped["MonitoringSession"] = relationship(back_populates="readings")
    assessments: Mapped[list["KineticsAssessment"]] = relationship(
        back_populates="reading", cascade="all, delete-orphan"
    )

    @validates("data_source")
    def _sync_source_stream(self, _key: str, value: str) -> str:
        """Derive the canonical source stream for ORM-created readings (legacy/test helpers)."""
        self.source_stream = telemetry_source_stream(value)
        return value

    @validates("source_stream")
    def _normalize_source_stream(self, _key: str, value: str) -> str:
        return telemetry_source_stream(value)


class KineticsAssessment(Base):
    """Versioned model inference table (strictly decoupled from immutable SensorReading)."""

    __tablename__ = "t_kinetics_assessment"
    __table_args__ = (
        Index("idx_kinetics_session_time", "session_id", "assessed_at"),
        Index("idx_kinetics_reading_ver", "reading_id", "model_version"),
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    reading_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_sensor_reading.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_monitoring_session.id", ondelete="CASCADE"), nullable=False
    )
    model_version: Mapped[str] = mapped_column(String(32), nullable=False, default="lacs-zfms-v1.0")
    lacs_release_rate_pct: Mapped[float] = mapped_column(Float, nullable=False)
    zfms_pod_activity: Mapped[float] = mapped_column(Float, nullable=False)
    zfms_sod_activity: Mapped[float] = mapped_column(Float, nullable=False)
    wound_stage: Mapped[str] = mapped_column(String(24), nullable=False)
    risk_score: Mapped[int] = mapped_column(Integer, nullable=False)
    assessed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    reading: Mapped["SensorReading"] = relationship(back_populates="assessments")


class Alert(Base):
    """Threshold alerts and patient SOS events with full clinician acknowledgement audit."""

    __tablename__ = "t_alert"
    __table_args__ = (Index("idx_alert_session_status", "session_id", "status"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_monitoring_session.id", ondelete="CASCADE"), nullable=False
    )
    reading_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_sensor_reading.id", ondelete="SET NULL"), nullable=True
    )
    alert_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="THRESHOLD"
    )  # THRESHOLD | SOS | DEVICE_QUALITY
    severity: Mapped[str] = mapped_column(String(16), nullable=False)  # INFO | WARNING | CRITICAL
    metric_name: Mapped[str] = mapped_column(String(32), nullable=False)
    metric_value: Mapped[str] = mapped_column(String(64), nullable=False)
    threshold_desc: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    recommendation: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="OPEN"
    )  # OPEN | ACKNOWLEDGED | RESOLVED
    # P0 SOS / Alert clinician acknowledgement fields
    acknowledged_by_user_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_by_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    session: Mapped["MonitoringSession"] = relationship(back_populates="alerts")


class AiReport(Base):
    """Persisted structured AI wound assessment report with 5-layer verification metadata."""

    __tablename__ = "t_ai_report"
    __table_args__ = (Index("idx_report_wound_time", "wound_id", "created_at"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    wound_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_monitoring_session.id", ondelete="SET NULL"), nullable=True
    )
    wound_stage: Mapped[str] = mapped_column(String(24), nullable=False)
    infection_risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    predicted_healing_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    lacs_release_advice: Mapped[str] = mapped_column(String(255), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="passed")
    summary_md: Mapped[str] = mapped_column(Text, nullable=False)
    charts_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    verification_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    citations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    model_used: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    wound: Mapped["Wound"] = relationship(back_populates="ai_reports")


class AiSession(Base):
    """RBAC-scoped AI clinical assistant conversation session."""

    __tablename__ = "t_ai_session"
    __table_args__ = (Index("idx_ai_session_user_time", "user_id", "updated_at"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="CASCADE"), nullable=False
    )
    wound_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False, default="临床辅助分析")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_mysql_naive, onupdate=now_mysql_naive
    )

    messages: Mapped[list["AiMessage"]] = relationship(
        back_populates="ai_session", cascade="all, delete-orphan"
    )


class AiMessage(Base):
    """Individual turn in an AI session with verified output, charts, and citations."""

    __tablename__ = "t_ai_message"
    __table_args__ = (Index("idx_ai_msg_session_time", "ai_session_id", "created_at"),)

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    ai_session_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_ai_session.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="passed")
    pipeline_trace_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    charts_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    verification_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    citations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    model_used: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    ai_session: Mapped["AiSession"] = relationship(back_populates="messages")


class KnowledgeAuditLog(Base):
    __tablename__ = "t_knowledge_audit_log"
    __table_args__ = (
        Index("idx_knowledge_audit_doc_created", "doc_id", "created_at"),
        Index("idx_knowledge_audit_action_created", "action", "created_at"),
    )
    id: Mapped[int] = mapped_column(
        AutoBigInt, nullable=False, primary_key=True, autoincrement=True
    )
    doc_id: Mapped[int] = mapped_column(AutoBigInt, nullable=False)
    file_sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="", default=""
    )
    doc_title: Mapped[str] = mapped_column(
        String(256), nullable=False, server_default="", default=""
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    operator_user_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="SET NULL"), nullable=True
    )
    operator_name: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="", default=""
    )
    detail: Mapped[str] = mapped_column(String(512), nullable=False, server_default="", default="")
    pending_vector_chunk_ids_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    vector_cleaned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)


class KnowledgeDoc(Base):
    """Independent medical & nanozyme RAG document metadata with sha256 deduplication."""

    __tablename__ = "t_knowledge_doc"
    __table_args__ = (
        Index("idx_knowledge_doc_status_ver", "status", "content_version", "updated_at"),
        Index("idx_doc_assertions_version", "assertions_version", "id"),
        UniqueConstraint("pmid", name="uq_knowledge_doc_pmid"),
        UniqueConstraint("source_origin", "external_id", name="uq_knowledge_doc_origin_ext"),
        Index("idx_knowledge_doc_lifecycle", "is_deleted", "status", "deleted_at", "created_at"),
        Index("idx_knowledge_doc_pmcid", "pmcid"),
        Index("idx_knowledge_doc_doi_norm", "doi_normalized"),
        Index("idx_knowledge_doc_import_batch", "import_batch_id"),
        {"sqlite_autoincrement": True},
    )
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("0"), default=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_by_user_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_user.id", ondelete="SET NULL"), nullable=True
    )
    deleted_by_name: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="", default=""
    )
    vector_cleanup_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("0"), default=False
    )
    source_origin: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="LOCAL_UPLOAD", default="LOCAL_UPLOAD"
    )
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    pmid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pmcid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    doi_normalized: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content_scope: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="FULL_TEXT", default="FULL_TEXT"
    )
    import_batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assertions_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    file_sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    authors_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    journal: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    publication_types_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    mesh_terms_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fulltext_source_channel: Mapped[str] = mapped_column(
        String(32), server_default="", nullable=False
    )
    fulltext_source_url: Mapped[str] = mapped_column(String(512), server_default="", nullable=False)
    title_zh: Mapped[str] = mapped_column(String(512), server_default="")
    collection_name: Mapped[str] = mapped_column(String(128), server_default="")
    fulltext_license: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    source_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="GUIDELINE"
    )  # GUIDELINE | SCI_PAPER | PROJECT_EXP | SOP
    evidence_level: Mapped[str] = mapped_column(
        String(24), nullable=False, default="LEVEL_2"
    )  # LEVEL_1A | LEVEL_2 | PRECLINICAL
    wound_tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    year: Mapped[int] = mapped_column(Integer, nullable=False, default=2025)
    doi_or_ref: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="INDEXED"
    )  # INDEXING | INDEXED | FAILED
    content_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=now_mysql_naive,
    )
    vector_status: Mapped[str] = mapped_column(String(24), nullable=False, default="NOT_CONFIGURED")
    vector_error: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    vector_indexed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="doc", cascade="all, delete-orphan"
    )


class _ChunkTimestamp(FunctionElement[datetime]):
    inherit_cache = True


@compiles(_ChunkTimestamp)
def _chunk_default(element: Any, compiler: Any, **kw: Any) -> str:
    return "CURRENT_TIMESTAMP"


@compiles(_ChunkTimestamp, "mysql")
def _mysql_chunk_default(element: Any, compiler: Any, **kw: Any) -> str:
    return "CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"


class KnowledgeChunk(Base):
    """Parent-Child medical literature chunk for hybrid retrieval & citation entailment."""

    __tablename__ = "t_knowledge_chunk"
    __table_args__ = (
        Index("idx_chunk_doc_role", "doc_id", "chunk_role"),
        Index("idx_knowledge_chunk_role_updated", "chunk_role", "updated_at"),
        {"sqlite_autoincrement": True},
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql"),
        nullable=False,
        server_default=_ChunkTimestamp(),
    )

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_knowledge_doc.id", ondelete="CASCADE"), nullable=False
    )
    parent_chunk_id: Mapped[int | None] = mapped_column(
        AutoBigInt, ForeignKey("t_knowledge_chunk.id", ondelete="CASCADE"), nullable=True
    )
    chunk_role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="CHILD"
    )  # PARENT | CHILD
    section_title: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    page_ref: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    supported_assertions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    doc: Mapped["KnowledgeDoc"] = relationship(back_populates="chunks")


event.listen(
    KnowledgeChunk.__table__,
    "after_create",
    DDL("""CREATE TRIGGER trg_chunk_version AFTER UPDATE ON t_knowledge_chunk
BEGIN
    UPDATE t_knowledge_doc SET content_version = content_version + 1,
        assertions_version = 0, updated_at = datetime('now', '+8 hours')
    WHERE id IN (OLD.doc_id, NEW.doc_id);
END""").execute_if(dialect="sqlite"),
)


class DemoRuntimeConfig(Base):
    __tablename__ = "t_demo_runtime_config"
    config_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    config_value: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_mysql_naive, onupdate=now_mysql_naive
    )


class DemoPatchPolicy(Base):
    __tablename__ = "t_demo_patch_policy"
    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True)
    patient_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_patient.id", ondelete="CASCADE")
    )
    wound_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("t_wound.id", ondelete="CASCADE"), unique=True
    )
    preset_key: Mapped[str] = mapped_column(String(32))
    default_used_hours: Mapped[float] = mapped_column(Float)
    default_scenario: Mapped[str] = mapped_column(String(32))
    auto_rotate_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("1")
    )
    demo_time_offset_seconds: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )
    hold_expired: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    rotation_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_rotated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_telemetry_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("1"), nullable=False
    )
    last_sampled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sample_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sample_lease_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sample_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    demo_scenario_mode: Mapped[str] = mapped_column(
        String(24), default="STANDARD", server_default="STANDARD", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_mysql_naive, onupdate=now_mysql_naive
    )


class RagImportSession(Base):
    __tablename__ = "t_rag_import_session"
    __table_args__ = (UniqueConstraint("owner", "request_key", name="uq_batch_request"),)
    uid: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner: Mapped[int] = mapped_column(AutoBigInt)
    request_key: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    lease_owner: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class RagImportItem(Base):
    __tablename__ = "t_rag_import_item"
    session_uid: Mapped[str] = mapped_column(
        ForeignKey("t_rag_import_session.uid", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(24), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class RagImportChunk(Base):
    __tablename__ = "t_rag_import_chunk"
    session_uid: Mapped[str] = mapped_column(
        ForeignKey("t_rag_import_session.uid", ondelete="CASCADE"), primary_key=True
    )
    file_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_mysql_naive)
