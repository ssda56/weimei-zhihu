"""Clinical profile, wound measurement, care event, and ternary monitoring session services."""

import contextlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import CursorResult, case, desc, false, func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import TokenPayload, UserRole
from app.models import (
    Alert,
    CareEvent,
    DemoPatchPolicy,
    DemoRuntimeConfig,
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patch,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive, to_mysql_naive
from app.schemas.clinical import (
    CareEventCreateRequest,
    CareEventResponse,
    DeviceResponse,
    LatestKineticsSummary,
    LatestReadingSummary,
    MonitoringSessionCreateRequest,
    MonitoringSessionResponse,
    PatchLifecycle,
    PatchLifecycleStatus,
    PatchResponse,
    PatientCreateRequest,
    PatientWithWoundsResponse,
    WoundCreateRequest,
    WoundMeasurementCreateRequest,
    WoundMeasurementResponse,
    WoundSummaryResponse,
)
from app.services.data_provenance import (
    REAL_MEASUREMENT_SOURCE,
    resolve_telemetry_context,
)
from app.services.telemetry.consumers.analytics import resolve_wound_current_stage

logger = get_logger(__name__)

# Number of 1-hour UTC+08:00 natural-day buckets used for daily valid coverage calculation.
DAILY_COVERAGE_HOURS = 24


def compute_today_valid_coverage_pct(
    valid_timestamps: Sequence[datetime],
    *,
    now: datetime,
) -> float:
    """Compute UTC+08:00 natural-day valid monitoring coverage across 24 hourly buckets."""
    now_naive = to_mysql_naive(now) or now
    day_start = now_naive.replace(hour=0, minute=0, second=0, microsecond=0)
    covered_hours: set[int] = set()
    for ts in valid_timestamps:
        ts_naive = to_mysql_naive(ts) or ts
        if day_start <= ts_naive <= now_naive:
            covered_hours.add(ts_naive.hour)
    return min(
        100.0,
        max(0.0, round((len(covered_hours) / float(DAILY_COVERAGE_HOURS)) * 100.0, 1)),
    )


async def _compute_wound_today_valid_coverage_pct(
    session: AsyncSession,
    wound_id: int,
    *,
    now: datetime,
) -> float:
    """Compute today's valid monitoring coverage across all sessions for a wound."""
    session_ids = list(
        (
            await session.scalars(
                select(MonitoringSession.id).where(MonitoringSession.wound_id == wound_id)
            )
        ).all()
    )
    if not session_ids:
        return 0.0

    wound_sources = list(
        (
            await session.scalars(
                select(SensorReading.data_source)
                .where(
                    SensorReading.session_id.in_(session_ids),
                    SensorReading.recorded_at <= now,
                )
                .distinct()
            )
        ).all()
    )
    ctx_mode, allowed_sources = resolve_telemetry_context(wound_sources)
    if ctx_mode == "EMPTY":
        return 0.0

    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    valid_timestamps = list(
        (
            await session.scalars(
                select(SensorReading.recorded_at).where(
                    SensorReading.session_id.in_(session_ids),
                    SensorReading.quality_status == "VALID",
                    SensorReading.recorded_at.between(day_start, now),
                    SensorReading.data_source.in_(allowed_sources),
                )
            )
        ).all()
    )
    return compute_today_valid_coverage_pct(valid_timestamps, now=now)


def _parse_json_dict(raw: str) -> dict[str, str]:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items()}
    except (ValueError, TypeError):
        pass
    return {}


def _parse_json_list(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    except (ValueError, TypeError):
        pass
    return []


DEMO_SWITCH = "demo_auto_rotate_enabled"


class RotationSkipped(Exception):
    """A newer session or changed policy superseded this request."""


def compute_patch_lifecycle(
    started_at: datetime,
    shelf_life_hours: int,
    now: datetime,
    *,
    is_simulated: bool,
    demo_time_offset_seconds: int = 0,
) -> PatchLifecycle:
    elapsed = max(0, round((now - started_at).total_seconds()))
    used = max(0, elapsed + (demo_time_offset_seconds if is_simulated else 0))
    left = max(0, shelf_life_hours * 3600 - used)
    state: PatchLifecycleStatus = (
        "EXPIRED"
        if left == 0
        else "CRITICAL"
        if left < 21600
        else "EXPIRING_SOON"
        if left <= 86400
        else "NORMAL"
    )
    return PatchLifecycle(
        effective_used_seconds=used, remaining_seconds=left, patch_lifecycle_status=state
    )


async def _build_wound_summary(session: AsyncSession, wound: Wound) -> WoundSummaryResponse:
    now = now_mysql_naive()
    active_sess = await session.scalar(
        select(MonitoringSession)
        .where(MonitoringSession.wound_id == wound.id, MonitoringSession.status == "ACTIVE")
        .order_by(desc(MonitoringSession.started_at))
        .limit(1)
    )

    session_resp: MonitoringSessionResponse | None = None
    latest_reading_resp: LatestReadingSummary | None = None
    latest_kinetics_resp: LatestKineticsSummary | None = None
    open_alert_count = 0
    today_coverage = await _compute_wound_today_valid_coverage_pct(
        session,
        wound.id,
        now=now,
    )

    if active_sess is not None:
        device = await session.scalar(select(Device).where(Device.id == active_sess.device_id))
        patch = await session.scalar(select(Patch).where(Patch.id == active_sess.patch_id))
        offset = (
            await session.scalar(
                select(DemoPatchPolicy.demo_time_offset_seconds)
                .join(Patient, Patient.id == DemoPatchPolicy.patient_id)
                .where(
                    Patient.is_simulated.is_(True),
                    DemoPatchPolicy.wound_id == wound.id,
                    DemoPatchPolicy.patient_id == wound.patient_id,
                )
            )
            if active_sess.is_simulated
            and device
            and device.is_simulated
            and patch
            and patch.is_simulated
            else 0
        )
        life = patch.shelf_life_hours if patch else 72
        session_resp = MonitoringSessionResponse(
            server_time=now,
            is_simulated=active_sess.is_simulated,
            shelf_life_hours=life,
            **compute_patch_lifecycle(
                active_sess.started_at,
                life,
                now,
                is_simulated=active_sess.is_simulated,
                demo_time_offset_seconds=offset or 0,
            ).model_dump(),
            id=active_sess.id,
            wound_id=active_sess.wound_id,
            device_id=active_sess.device_id,
            patch_id=active_sess.patch_id,
            device_uid=device.device_uid if device else "",
            patch_sn=patch.patch_sn if patch else "",
            status=active_sess.status,
            started_at=active_sess.started_at,
            ended_at=active_sess.ended_at,
            end_reason=active_sess.end_reason,
            cumulative_lacs_release_pct=round(active_sess.cumulative_lacs_release_pct, 2),
        )

        session_sources = list(
            (
                await session.scalars(
                    select(SensorReading.data_source)
                    .where(
                        SensorReading.session_id == active_sess.id, SensorReading.recorded_at <= now
                    )
                    .distinct()
                )
            ).all()
        )
        ctx_mode, allowed_sources = resolve_telemetry_context(session_sources)
        enforce_real = ctx_mode == "CLINICAL"

        latest_valid_stmt = select(SensorReading).where(
            SensorReading.session_id == active_sess.id,
            SensorReading.quality_status != "INVALID",
            SensorReading.recorded_at <= now,
        )
        if enforce_real:
            latest_valid_stmt = latest_valid_stmt.where(
                SensorReading.data_source.in_(allowed_sources)
            )
        latest_valid = await session.scalar(
            latest_valid_stmt.order_by(
                desc(SensorReading.recorded_at), desc(SensorReading.id)
            ).limit(1)
        )
        if latest_valid is not None:
            latest_reading_resp = LatestReadingSummary(
                id=latest_valid.id,
                session_id=latest_valid.session_id,
                seq_no=latest_valid.seq_no,
                recorded_at=latest_valid.recorded_at,
                ph_value=latest_valid.ph_value,
                ros_umol=latest_valid.ros_umol,
                glucose_mmol=latest_valid.glucose_mmol,
                temp_c=latest_valid.temp_c,
                humidity_pct=latest_valid.humidity_pct,
                conductivity_ms=latest_valid.conductivity_ms,
                data_source=latest_valid.data_source,
                calibration_version=latest_valid.calibration_version,
                quality_status=latest_valid.quality_status,
                metric_quality=_parse_json_dict(latest_valid.metric_quality_json),
                quality_flags=_parse_json_list(latest_valid.quality_flags_json),
            )

        latest_kin_stmt = (
            select(KineticsAssessment)
            .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
            .where(
                KineticsAssessment.session_id == active_sess.id,
                KineticsAssessment.assessed_at <= now,
                SensorReading.recorded_at <= now,
            )
        )
        if enforce_real:
            latest_kin_stmt = latest_kin_stmt.where(SensorReading.data_source.in_(allowed_sources))
        latest_kin = await session.scalar(
            latest_kin_stmt.order_by(
                desc(KineticsAssessment.assessed_at), desc(KineticsAssessment.id)
            ).limit(1)
        )
        if latest_kin is not None:
            latest_kinetics_resp = LatestKineticsSummary(
                id=latest_kin.id,
                reading_id=latest_kin.reading_id,
                session_id=latest_kin.session_id,
                model_version=latest_kin.model_version,
                lacs_release_rate_pct=latest_kin.lacs_release_rate_pct,
                zfms_pod_activity=latest_kin.zfms_pod_activity,
                zfms_sod_activity=latest_kin.zfms_sod_activity,
                wound_stage=latest_kin.wound_stage,
                risk_score=latest_kin.risk_score,
                assessed_at=latest_kin.assessed_at,
            )

        open_alert_stmt = select(func.count(Alert.id)).where(
            Alert.session_id == active_sess.id,
            Alert.status.in_(("OPEN", "ACKNOWLEDGED")),
        )
        if enforce_real:
            open_alert_stmt = open_alert_stmt.outerjoin(
                SensorReading, Alert.reading_id == SensorReading.id
            ).where(
                or_(
                    Alert.reading_id.is_(None),
                    SensorReading.data_source.in_(allowed_sources),
                )
            )
        open_count = await session.scalar(open_alert_stmt)
        open_alert_count = int(open_count or 0)

    latest_meas = await session.scalar(
        select(WoundMeasurement)
        .where(
            WoundMeasurement.wound_id == wound.id,
            WoundMeasurement.measured_at <= now,
            WoundMeasurement.data_source == REAL_MEASUREMENT_SOURCE,
        )
        .order_by(desc(WoundMeasurement.measured_at), desc(WoundMeasurement.id))
        .limit(1)
    )
    if latest_meas is None:
        latest_meas = await session.scalar(
            select(WoundMeasurement)
            .where(WoundMeasurement.wound_id == wound.id, WoundMeasurement.measured_at <= now)
            .order_by(desc(WoundMeasurement.measured_at), desc(WoundMeasurement.id))
            .limit(1)
        )
    latest_meas_resp: WoundMeasurementResponse | None = None
    if latest_meas is not None:
        recorder_name = ""
        if latest_meas.recorded_by_user_id is not None:
            recorder = await session.scalar(
                select(User).where(User.id == latest_meas.recorded_by_user_id)
            )
            recorder_name = recorder.full_name if recorder else ""
        latest_meas_resp = WoundMeasurementResponse(
            id=latest_meas.id,
            wound_id=latest_meas.wound_id,
            measured_at=latest_meas.measured_at,
            area_cm2=latest_meas.area_cm2,
            depth_mm=latest_meas.depth_mm,
            exudate_level=latest_meas.exudate_level,
            granulation_pct=latest_meas.granulation_pct,
            stage_label=latest_meas.stage_label,
            data_source=latest_meas.data_source,
            recorded_by_user_id=latest_meas.recorded_by_user_id,
            recorded_by_name=recorder_name,
            notes=latest_meas.notes,
        )

    return WoundSummaryResponse(
        id=wound.id,
        patient_id=wound.patient_id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        initial_area_cm2=wound.initial_area_cm2,
        current_stage=wound.current_stage,
        next_dressing_due_at=wound.next_dressing_due_at,
        status=wound.status,
        onset_date=wound.onset_date,
        notes=wound.notes,
        active_session=session_resp,
        latest_valid_reading=latest_reading_resp,
        latest_kinetics=latest_kinetics_resp,
        latest_measurement=latest_meas_resp,
        open_alert_count=open_alert_count,
        today_valid_coverage_pct=today_coverage,
    )


async def list_patients_for_user(
    session: AsyncSession,
    current_user: TokenPayload,
) -> list[PatientWithWoundsResponse]:
    """List authorized patients (DOCTOR: all, PATIENT: self only) with wound summaries."""
    stmt = select(Patient).order_by(Patient.id)
    if current_user.role == UserRole.PATIENT:
        if current_user.linked_patient_id is None:
            return []
        stmt = stmt.where(Patient.id == current_user.linked_patient_id)

    patients = list((await session.scalars(stmt)).all())
    results: list[PatientWithWoundsResponse] = []
    for patient in patients:
        wounds = list(
            (
                await session.scalars(
                    select(Wound).where(Wound.patient_id == patient.id).order_by(Wound.id)
                )
            ).all()
        )
        wound_summaries = [await _build_wound_summary(session, w) for w in wounds]
        results.append(
            PatientWithWoundsResponse(
                id=patient.id,
                patient_code=patient.patient_code,
                name=patient.name,
                age=patient.age,
                gender=patient.gender,
                ward=patient.ward,
                baseline_glucose=patient.baseline_glucose,
                attending_doctor=patient.attending_doctor,
                care_mode=patient.care_mode,
                status=patient.status,
                notes=patient.notes,
                created_at=patient.created_at,
                wounds=wound_summaries,
            )
        )
    return results


async def create_patient(
    session: AsyncSession,
    req: PatientCreateRequest,
) -> PatientWithWoundsResponse:
    """Create a new patient profile (DOCTOR only)."""
    existing = await session.scalar(
        select(Patient).where(Patient.patient_code == req.patient_code.strip())
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Patient code '{req.patient_code}' already exists",
        )

    patient = Patient(
        patient_code=req.patient_code.strip(),
        name=req.name.strip(),
        age=req.age,
        gender=req.gender.strip(),
        ward=req.ward.strip(),
        baseline_glucose=req.baseline_glucose,
        attending_doctor=req.attending_doctor.strip(),
        care_mode=req.care_mode,
        status=req.status,
        notes=req.notes,
    )
    session.add(patient)
    await session.commit()
    await session.refresh(patient)
    logger.info("patient_created", patient_id=patient.id, patient_code=patient.patient_code)
    return PatientWithWoundsResponse(
        id=patient.id,
        patient_code=patient.patient_code,
        name=patient.name,
        age=patient.age,
        gender=patient.gender,
        ward=patient.ward,
        baseline_glucose=patient.baseline_glucose,
        attending_doctor=patient.attending_doctor,
        care_mode=patient.care_mode,
        status=patient.status,
        notes=patient.notes,
        created_at=patient.created_at,
        wounds=[],
    )


async def create_wound(
    session: AsyncSession,
    patient_id: int,
    req: WoundCreateRequest,
) -> WoundSummaryResponse:
    """Add a new wound aggregate under a patient (DOCTOR only)."""
    patient = await session.scalar(select(Patient).where(Patient.id == patient_id))
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found")

    existing = await session.scalar(select(Wound).where(Wound.wound_code == req.wound_code.strip()))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Wound code '{req.wound_code}' already exists",
        )

    wound = Wound(
        patient_id=patient_id,
        wound_code=req.wound_code.strip(),
        wound_type=req.wound_type,
        wound_site=req.wound_site.strip(),
        initial_area_cm2=req.initial_area_cm2,
        current_stage=req.current_stage,
        next_dressing_due_at=to_mysql_naive(req.next_dressing_due_at),
        onset_date=to_mysql_naive(req.onset_date) or now_mysql_naive(),
        notes=req.notes,
    )
    session.add(wound)
    await session.commit()
    await session.refresh(wound)
    logger.info("wound_created", wound_id=wound.id, wound_code=wound.wound_code)
    return await _build_wound_summary(session, wound)


async def list_wound_measurements(
    session: AsyncSession,
    wound_id: int,
) -> list[WoundMeasurementResponse]:
    """List macroscopic follow-up measurements ordered chronologically."""
    rows = list(
        (
            await session.scalars(
                select(WoundMeasurement)
                .where(WoundMeasurement.wound_id == wound_id)
                .order_by(WoundMeasurement.measured_at.asc(), WoundMeasurement.id.asc())
            )
        ).all()
    )
    user_ids = {r.recorded_by_user_id for r in rows if r.recorded_by_user_id is not None}
    user_map: dict[int, str] = {}
    if user_ids:
        users = list((await session.scalars(select(User).where(User.id.in_(user_ids)))).all())
        user_map = {u.id: u.full_name for u in users}

    return [
        WoundMeasurementResponse(
            id=row.id,
            wound_id=row.wound_id,
            measured_at=row.measured_at,
            area_cm2=row.area_cm2,
            depth_mm=row.depth_mm,
            exudate_level=row.exudate_level,
            granulation_pct=row.granulation_pct,
            stage_label=row.stage_label,
            data_source=row.data_source,
            recorded_by_user_id=row.recorded_by_user_id,
            recorded_by_name=user_map.get(row.recorded_by_user_id or -1, ""),
            notes=row.notes,
        )
        for row in rows
    ]


async def create_wound_measurement(
    session: AsyncSession,
    wound: Wound,
    current_user: TokenPayload,
    req: WoundMeasurementCreateRequest,
) -> WoundMeasurementResponse:
    """Record a clinician wound measurement and resolve authoritative wound stage."""
    wound_id = wound.id
    measured_at = to_mysql_naive(req.measured_at) or now_mysql_naive()
    use_row_locks = session.get_bind().dialect.name != "sqlite"

    try:
        target_wound: Wound = wound
        if use_row_locks:
            # Start a fresh transaction before acquiring the t_wound row lock so InnoDB
            # REPEATABLE READ observes the latest committed kinetics before resolving stage.
            if (
                session.in_transaction()
                and not session.new
                and not session.dirty
                and not session.deleted
            ):
                await session.rollback()
            locked_wound = await session.scalar(
                select(Wound).where(Wound.id == wound_id).with_for_update()
            )
            if locked_wound is None:
                await session.rollback()
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wound not found")
            target_wound = locked_wound

        measurement = WoundMeasurement(
            wound_id=target_wound.id,
            measured_at=measured_at,
            area_cm2=req.area_cm2,
            depth_mm=req.depth_mm,
            exudate_level=req.exudate_level,
            granulation_pct=req.granulation_pct,
            stage_label=req.stage_label,
            data_source=req.data_source,
            recorded_by_user_id=current_user.user_id,
            notes=req.notes,
        )
        session.add(measurement)
        await session.flush()
        await resolve_wound_current_stage(session, target_wound)
        await session.commit()
        await session.refresh(measurement)
    except BaseException:
        with contextlib.suppress(Exception):
            await session.rollback()
        raise

    logger.info(
        "wound_measurement_recorded",
        wound_id=target_wound.id,
        measurement_id=measurement.id,
        area_cm2=measurement.area_cm2,
        data_source=measurement.data_source,
    )
    return WoundMeasurementResponse(
        id=measurement.id,
        wound_id=measurement.wound_id,
        measured_at=measurement.measured_at,
        area_cm2=measurement.area_cm2,
        depth_mm=measurement.depth_mm,
        exudate_level=measurement.exudate_level,
        granulation_pct=measurement.granulation_pct,
        stage_label=measurement.stage_label,
        data_source=measurement.data_source,
        recorded_by_user_id=measurement.recorded_by_user_id,
        recorded_by_name=current_user.full_name,
        notes=measurement.notes,
    )


async def list_care_events(
    session: AsyncSession,
    wound_id: int,
) -> list[CareEventResponse]:
    """List clinical nursing events and patient-reported symptoms for a wound."""
    rows = list(
        (
            await session.scalars(
                select(CareEvent)
                .where(CareEvent.wound_id == wound_id)
                .order_by(desc(CareEvent.occurred_at), desc(CareEvent.id))
            )
        ).all()
    )
    user_ids = {r.operator_user_id for r in rows if r.operator_user_id is not None}
    user_map: dict[int, User] = {}
    if user_ids:
        users = list((await session.scalars(select(User).where(User.id.in_(user_ids)))).all())
        user_map = {u.id: u for u in users}

    results: list[CareEventResponse] = []
    for row in rows:
        op = user_map.get(row.operator_user_id or -1)
        results.append(
            CareEventResponse(
                id=row.id,
                wound_id=row.wound_id,
                session_id=row.session_id,
                operator_user_id=row.operator_user_id,
                operator_name=op.full_name if op else "系统",
                operator_role=op.role if op else "DOCTOR",
                event_type=row.event_type,
                title=row.title,
                detail=row.detail,
                occurred_at=row.occurred_at,
            )
        )
    return results


async def create_care_event(
    session: AsyncSession,
    wound: Wound,
    current_user: TokenPayload,
    req: CareEventCreateRequest,
) -> CareEventResponse:
    """Create a care event; PATIENT role is strictly restricted to PATIENT_SYMPTOM."""
    if current_user.role == UserRole.PATIENT and req.event_type != "PATIENT_SYMPTOM":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Patients may only submit PATIENT_SYMPTOM care events",
        )

    session_id = req.session_id
    if session_id is None:
        active_sess = await session.scalar(
            select(MonitoringSession)
            .where(MonitoringSession.wound_id == wound.id, MonitoringSession.status == "ACTIVE")
            .limit(1)
        )
        session_id = active_sess.id if active_sess is not None else None

    event = CareEvent(
        wound_id=wound.id,
        session_id=session_id,
        operator_user_id=current_user.user_id,
        event_type=req.event_type,
        title=req.title.strip(),
        detail=req.detail,
        occurred_at=to_mysql_naive(req.occurred_at) or now_mysql_naive(),
    )
    session.add(event)
    await session.commit()
    await session.refresh(event)
    logger.info(
        "care_event_created",
        wound_id=wound.id,
        event_id=event.id,
        event_type=event.event_type,
        role=current_user.role.value,
    )
    return CareEventResponse(
        id=event.id,
        wound_id=event.wound_id,
        session_id=event.session_id,
        operator_user_id=event.operator_user_id,
        operator_name=current_user.full_name,
        operator_role=current_user.role.value,
        event_type=event.event_type,
        title=event.title,
        detail=event.detail,
        occurred_at=event.occurred_at,
    )


async def list_devices(session: AsyncSession) -> list[DeviceResponse]:
    """Return all ESP32-S3 mainboards with their active session binding."""
    devices = list((await session.scalars(select(Device).order_by(Device.id))).all())
    active_sessions = list(
        (
            await session.scalars(
                select(MonitoringSession).where(MonitoringSession.status == "ACTIVE")
            )
        ).all()
    )
    by_device = {s.device_id: s for s in active_sessions}

    return [
        DeviceResponse(
            id=d.id,
            device_uid=d.device_uid,
            firmware_version=d.firmware_version,
            comm_mode=d.comm_mode,
            battery_pct=d.battery_pct,
            battery_mv=d.battery_mv,
            charging_state=d.charging_state,
            mux_channel_health=_parse_json_dict(d.mux_channel_health_json),
            sleep_duty_cycle=d.sleep_duty_cycle,
            parylene_status=d.parylene_status,
            last_seen_at=d.last_seen_at,
            is_online=d.is_online,
            active_session_id=by_device[d.id].id if d.id in by_device else None,
            active_wound_id=by_device[d.id].wound_id if d.id in by_device else None,
        )
        for d in devices
    ]


async def list_patches(
    session: AsyncSession,
    status_filter: str | None = None,
) -> list[PatchResponse]:
    """Return disposable smart patch inventory with optional status filter."""
    stmt = select(Patch).order_by(Patch.id)
    if status_filter:
        stmt = stmt.where(Patch.status == status_filter.upper())
    patches = list((await session.scalars(stmt)).all())
    return [
        PatchResponse(
            id=p.id,
            patch_sn=p.patch_sn,
            batch_no=p.batch_no,
            patch_model=p.patch_model,
            lacs_grafting_pct=p.lacs_grafting_pct,
            zfms_loading_ug_ml=p.zfms_loading_ug_ml,
            shelf_life_hours=p.shelf_life_hours,
            status=p.status,
            manufactured_at=p.manufactured_at,
            expires_at=p.expires_at,
        )
        for p in patches
    ]


@dataclass(frozen=True)
class _SessionTargets:
    """Rows participating in a single wound/device replacement transaction."""

    wound: Wound
    device: Device
    active: list[MonitoringSession]


async def _lock_session_targets(
    session: AsyncSession,
    req: MonitoringSessionCreateRequest,
    *,
    use_row_locks: bool,
    auto_create_sim_patch: bool,
) -> _SessionTargets:
    """Lock wound, device, then active sessions by ID, matching telemetry ingest."""
    if auto_create_sim_patch and not use_row_locks:
        # SQLite ignores FOR UPDATE. Acquire its writer reservation before the snapshot.
        await session.execute(update(Wound).where(false()).values(id=Wound.id))
    wound_stmt = (
        select(Wound).where(Wound.id == req.wound_id).execution_options(populate_existing=True)
    )
    if use_row_locks:
        wound_stmt = wound_stmt.with_for_update()
    wound = await session.scalar(wound_stmt)
    if wound is None:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wound not found")

    device_stmt = (
        select(Device).where(Device.id == req.device_id).execution_options(populate_existing=True)
    )
    if use_row_locks:
        device_stmt = device_stmt.with_for_update()
    device = await session.scalar(device_stmt)
    if device is None:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")

    active_stmt = (
        select(MonitoringSession)
        .where(
            MonitoringSession.status == "ACTIVE",
            or_(
                MonitoringSession.wound_id == wound.id,
                MonitoringSession.device_id == device.id,
            ),
        )
        .order_by(MonitoringSession.id.asc())
    )
    if use_row_locks:
        active_stmt = active_stmt.with_for_update()
    existing_active = list(
        (await session.scalars(active_stmt.execution_options(populate_existing=True))).all()
    )
    return _SessionTargets(wound, device, existing_active)


async def _require_auto_rotation_due(
    session: AsyncSession,
    previous: MonitoringSession,
    old: Patch,
    policy: DemoPatchPolicy,
    now: datetime,
) -> None:
    """Recheck the global switch, patient policy and expiry under the same locks."""
    switch = await session.get(
        DemoRuntimeConfig, DEMO_SWITCH, with_for_update=True, populate_existing=True
    )
    lifecycle = compute_patch_lifecycle(
        previous.started_at,
        old.shelf_life_hours,
        now,
        is_simulated=True,
        demo_time_offset_seconds=policy.demo_time_offset_seconds,
    )
    if not (
        switch
        and switch.config_value == "true"
        and policy.auto_rotate_enabled
        and not policy.hold_expired
        and lifecycle.remaining_seconds == 0
    ):
        raise RotationSkipped


async def _generate_simulated_patch(
    session: AsyncSession,
    targets: _SessionTargets,
    previous: MonitoringSession,
    policy: DemoPatchPolicy,
    now: datetime,
    *,
    check_expiry: bool,
    reset_preset: bool,
) -> tuple[int, int]:
    """Validate the entire simulation chain before creating a replacement and its offset."""
    wound, device = targets.wound, targets.device
    if not (
        len(targets.active) == 1
        and previous.device_id == device.id
        and previous.is_simulated
        and device.is_simulated
    ):
        raise HTTPException(400, "仅允许操作模拟监测会话")
    patient = await session.get(
        Patient, wound.patient_id, with_for_update=True, populate_existing=True
    )
    old = await session.get(Patch, previous.patch_id, with_for_update=True, populate_existing=True)
    if not (
        patient and patient.is_simulated and old and old.is_simulated and old.status == "IN_USE"
    ):
        raise HTTPException(400, "模拟患者或耗材不匹配")
    if check_expiry:
        await _require_auto_rotation_due(session, previous, old, policy, now)

    generated = Patch(
        is_simulated=True,
        patch_sn=f"PATCH-SIM-{wound.id}-{uuid4().hex}",
        batch_no="DEMO-SIM-AUTO",
        patch_model=old.patch_model,
        shelf_life_hours=72,
        manufactured_at=now,
        expires_at=now + timedelta(days=365),
    )
    session.add(generated)
    await session.flush()
    policy.rotation_count += 1
    policy.last_rotated_at = now
    offset = 0
    if reset_preset:
        policy.auto_rotate_enabled = True
        offset = int(policy.default_used_hours * 3600)
    return generated.id, offset


async def _prepare_session_patch(
    session: AsyncSession,
    targets: _SessionTargets,
    patch_id: int,
    now: datetime,
    *,
    expected_active_session_id: int | None,
    auto_create_sim_patch: bool,
    check_expiry: bool,
    reset_preset: bool,
) -> tuple[int, int]:
    """Resolve the patch ID and demo offset for both manual and simulated changes."""
    wound = targets.wound
    previous = next((s for s in targets.active if s.wound_id == wound.id), None)
    if expected_active_session_id is not None and (
        not previous or previous.id != expected_active_session_id
    ):
        raise RotationSkipped
    policy = await session.scalar(
        select(DemoPatchPolicy)
        .where(DemoPatchPolicy.wound_id == wound.id, DemoPatchPolicy.patient_id == wound.patient_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    offset = 0
    if auto_create_sim_patch:
        if not (expected_active_session_id and previous and policy):
            raise HTTPException(400, "仅允许操作模拟监测会话")
        patch_id, offset = await _generate_simulated_patch(
            session,
            targets,
            previous,
            policy,
            now,
            check_expiry=check_expiry,
            reset_preset=reset_preset,
        )
    if policy and previous and previous.is_simulated:
        policy.demo_time_offset_seconds = offset
        policy.hold_expired = False
    return patch_id, offset


async def _claim_session_patch(
    session: AsyncSession, patch_id: int, now: datetime, *, use_row_locks: bool
) -> tuple[Patch, str, str]:
    """Claim an unexpired patch and retain its serial and batch for the care event."""
    patch_stmt = select(Patch).where(Patch.id == patch_id)
    if use_row_locks:
        patch_stmt = patch_stmt.with_for_update()
    new_patch = await session.scalar(patch_stmt)
    if new_patch is None:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patch not found")

    new_patch_sn = new_patch.patch_sn
    new_patch_batch_no = new_patch.batch_no
    new_patch_status = new_patch.status
    new_patch_expires_at = new_patch.expires_at

    if new_patch_status != "UNUSED":
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Patch '{new_patch_sn}' is not available (status={new_patch_status})",
        )

    if new_patch_expires_at is not None and new_patch_expires_at <= now:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"贴片 '{new_patch_sn}' 已过库存有效期"
                f"（expires_at={new_patch_expires_at.isoformat(sep=' ')}），禁止启用"
            ),
        )

    claim = await session.execute(
        update(Patch)
        .where(
            Patch.id == patch_id,
            Patch.status == "UNUSED",
            or_(Patch.expires_at.is_(None), Patch.expires_at > now),
        )
        .values(status="IN_USE")
    )
    claimed_rows = claim.rowcount if isinstance(claim, CursorResult) else 0
    if claimed_rows != 1:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Patch '{new_patch_sn}' is not available "
                "(expired or already claimed by another concurrent session)"
            ),
        )
    return new_patch, new_patch_sn, new_patch_batch_no


async def _close_active_sessions(
    session: AsyncSession,
    targets: _SessionTargets,
    new_patch: Patch,
    end_reason: str,
    now: datetime,
    *,
    use_row_locks: bool,
) -> tuple[list[int], list[str]]:
    """Close both wound and device conflicts before inserting their replacement."""
    closed_ids: list[int] = []
    replaced_patch_sns: list[str] = []
    for old_sess in targets.active:
        old_sess.status = "CLOSED"
        old_sess.ended_at = now
        if old_sess.wound_id == targets.wound.id:
            old_sess.end_reason = end_reason
        else:
            old_sess.end_reason = "DEVICE_SWAP"
        closed_ids.append(old_sess.id)

        old_patch_stmt = select(Patch).where(Patch.id == old_sess.patch_id)
        if use_row_locks:
            old_patch_stmt = old_patch_stmt.with_for_update()
        old_patch = await session.scalar(old_patch_stmt)
        if old_patch is not None and old_patch.id != new_patch.id:
            old_patch.status = "REPLACED"
            replaced_patch_sns.append(old_patch.patch_sn)

    # Ensure old ACTIVE sessions transition to CLOSED in DB before inserting
    # the new ACTIVE session (required by DB-level active-session uniqueness).
    if targets.active:
        await session.flush()
    return closed_ids, replaced_patch_sns


async def _open_monitoring_session(
    session: AsyncSession,
    targets: _SessionTargets,
    new_patch: Patch,
    now: datetime,
    *,
    auto_create_sim_patch: bool,
    is_simulated: bool | None,
) -> MonitoringSession:
    """Only mark a manual session simulated when its device, patch and patient agree."""
    wound, device = targets.wound, targets.device
    simulated = auto_create_sim_patch or bool(
        is_simulated
        and device.is_simulated
        and new_patch.is_simulated
        and await session.scalar(select(Patient.is_simulated).where(Patient.id == wound.patient_id))
    )
    new_session = MonitoringSession(
        is_simulated=simulated,
        wound_id=wound.id,
        device_id=device.id,
        patch_id=new_patch.id,
        status="ACTIVE",
        started_at=now,
        ended_at=None,
        end_reason=None,
        cumulative_lacs_release_pct=0.0,
        lacs_integral_source_mode="",
        lacs_last_assessed_at=None,
        lacs_last_assessment_id=None,
        lacs_last_release_rate_pct=None,
    )
    session.add(new_session)
    await session.flush()
    return new_session


async def create_monitoring_session(
    session: AsyncSession,
    current_user: TokenPayload | None,
    req: MonitoringSessionCreateRequest,
    *,
    operator_user_id: int | None = None,
    event_title: str | None = None,
    is_simulated: bool | None = None,
    expected_active_session_id: int | None = None,
    auto_create_sim_patch: bool = False,
    check_expiry: bool = False,
    reset_preset: bool = False,
    now: datetime | None = None,
) -> MonitoringSessionResponse:
    """Atomically enforce Single Active Session invariant for both DEVICE and WOUND.

    When replacing an active session/patch:
    1. On MySQL, locks `t_wound` -> `t_device` -> active `t_monitoring_session` (id ASC)
       with `SELECT ... FOR UPDATE` in deterministic order to prevent deadlocks.
    2. Atomically claims the target `UNUSED` patch via conditional `UPDATE`.
    3. Closes any existing ACTIVE sessions on the target wound/device, marks replaced
       patches as `REPLACED`, and flushes before inserting the new ACTIVE session.
    4. Opens the new ACTIVE `t_monitoring_session` and logs `t_care_event('PATCH_CHANGE')`.
    """
    bind = session.get_bind()
    use_row_locks = bind.dialect.name != "sqlite"

    try:
        targets = await _lock_session_targets(
            session,
            req,
            use_row_locks=use_row_locks,
            auto_create_sim_patch=auto_create_sim_patch,
        )
        wound, device = targets.wound, targets.device
        now = now or now_mysql_naive()
        patch_id, offset = await _prepare_session_patch(
            session,
            targets,
            req.patch_id,
            now,
            expected_active_session_id=expected_active_session_id,
            auto_create_sim_patch=auto_create_sim_patch,
            check_expiry=check_expiry,
            reset_preset=reset_preset,
        )
        new_patch, new_patch_sn, new_patch_batch_no = await _claim_session_patch(
            session, patch_id, now, use_row_locks=use_row_locks
        )
        closed_ids, replaced_patch_sns = await _close_active_sessions(
            session, targets, new_patch, req.end_reason, now, use_row_locks=use_row_locks
        )
        new_session = await _open_monitoring_session(
            session,
            targets,
            new_patch,
            now,
            auto_create_sim_patch=auto_create_sim_patch,
            is_simulated=is_simulated,
        )
        simulated = new_session.is_simulated

        detail_parts = [
            f"主控板 {device.device_uid} 绑定新贴片 {new_patch_sn} (批次 {new_patch_batch_no})"
        ]
        if replaced_patch_sns:
            detail_parts.append(f"，替换旧贴片 {', '.join(replaced_patch_sns)}")
        if req.detail.strip():
            detail_parts.append(f"；备注：{req.detail.strip()}")

        patch_event = CareEvent(
            wound_id=wound.id,
            session_id=new_session.id,
            operator_user_id=operator_user_id
            if operator_user_id is not None
            else current_user.user_id
            if current_user
            else None,
            event_type="PATCH_CHANGE",
            title=event_title or f"更换智能贴片 ({new_patch.patch_sn})",
            detail="".join(detail_parts),
            occurred_at=now,
        )
        session.add(patch_event)
        await session.commit()
    except (RotationSkipped, HTTPException):
        await session.rollback()
        raise
    except IntegrityError as exc:
        await session.rollback()
        logger.warning(
            "monitoring_session_integrity_conflict",
            wound_id=req.wound_id,
            device_id=req.device_id,
            patch_id=req.patch_id,
            exc_type=type(exc.orig).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Monitoring session conflict: active session or patch already bound",
        ) from exc
    except OperationalError as exc:
        await session.rollback()
        err_msg = str(exc.orig) if exc.orig is not None else str(exc)
        if not use_row_locks and "locked" in err_msg.lower():
            logger.warning(
                "monitoring_session_sqlite_lock_conflict",
                wound_id=req.wound_id,
                device_id=req.device_id,
                patch_id=req.patch_id,
                exc_type=type(exc.orig).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent monitoring session update conflict; please retry",
            ) from exc
        raise

    logger.info(
        "monitoring_session_started",
        session_id=new_session.id,
        wound_id=wound.id,
        device_uid=device.device_uid,
        patch_sn=new_patch.patch_sn,
        closed_sessions=closed_ids,
    )
    return MonitoringSessionResponse(
        id=new_session.id,
        server_time=now,
        is_simulated=simulated,
        shelf_life_hours=new_patch.shelf_life_hours,
        **compute_patch_lifecycle(
            now,
            new_patch.shelf_life_hours,
            now,
            is_simulated=simulated,
            demo_time_offset_seconds=offset,
        ).model_dump(),
        wound_id=new_session.wound_id,
        device_id=new_session.device_id,
        patch_id=new_session.patch_id,
        device_uid=device.device_uid,
        patch_sn=new_patch.patch_sn,
        status=new_session.status,
        started_at=new_session.started_at,
        ended_at=new_session.ended_at,
        end_reason=new_session.end_reason,
        cumulative_lacs_release_pct=new_session.cumulative_lacs_release_pct,
        closed_session_ids=closed_ids,
        patch_change_event_id=patch_event.id,
    )


async def list_wound_sessions(
    session: AsyncSession,
    wound: Wound,
) -> list[MonitoringSessionResponse]:
    """Return all ACTIVE + CLOSED monitoring sessions for an authorized wound.

    Ordering is deterministic: ACTIVE first, then newest started_at / id.  Each row carries
    its own device_uid, patch_sn and patch lifecycle snapshot so historical (closed) sessions
    remain readable without loading the current patch inventory.
    """
    now = now_mysql_naive()
    rows = (
        await session.execute(
            select(MonitoringSession, Device, Patch)
            .outerjoin(Device, Device.id == MonitoringSession.device_id)
            .outerjoin(Patch, Patch.id == MonitoringSession.patch_id)
            .where(MonitoringSession.wound_id == wound.id)
            .order_by(
                case((MonitoringSession.status == "ACTIVE", 0), else_=1),
                MonitoringSession.started_at.desc(),
                MonitoringSession.id.desc(),
            )
        )
    ).all()
    if not rows:
        return []

    patient_is_simulated = bool(
        await session.scalar(select(Patient.is_simulated).where(Patient.id == wound.patient_id))
    )
    demo_offset = 0
    if patient_is_simulated:
        demo_offset = int(
            await session.scalar(
                select(DemoPatchPolicy.demo_time_offset_seconds).where(
                    DemoPatchPolicy.wound_id == wound.id
                )
            )
            or 0
        )

    responses: list[MonitoringSessionResponse] = []
    for monitoring_session, device, patch in rows:
        shelf_life_hours = patch.shelf_life_hours if patch is not None else 72
        offset = (
            demo_offset
            if monitoring_session.is_simulated
            and patient_is_simulated
            and device is not None
            and device.is_simulated
            and patch is not None
            and patch.is_simulated
            else 0
        )
        responses.append(
            MonitoringSessionResponse(
                id=monitoring_session.id,
                wound_id=monitoring_session.wound_id,
                device_id=monitoring_session.device_id,
                patch_id=monitoring_session.patch_id,
                device_uid=device.device_uid if device is not None else None,
                patch_sn=patch.patch_sn if patch is not None else None,
                status=monitoring_session.status,
                started_at=monitoring_session.started_at,
                ended_at=monitoring_session.ended_at,
                end_reason=monitoring_session.end_reason,
                cumulative_lacs_release_pct=round(
                    monitoring_session.cumulative_lacs_release_pct, 2
                ),
                is_simulated=monitoring_session.is_simulated,
                shelf_life_hours=shelf_life_hours,
                server_time=now,
                **compute_patch_lifecycle(
                    monitoring_session.started_at,
                    shelf_life_hours,
                    now,
                    is_simulated=monitoring_session.is_simulated,
                    demo_time_offset_seconds=offset,
                ).model_dump(),
            )
        )
    return responses
