"""Consumer 3: Versioned LACS (4% grafting) tri-responsive & ZFMs POD/SOD analytics engine."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import METRIC_REGISTRY
from app.models import (
    KineticsAssessment,
    MonitoringSession,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.services.data_provenance import (
    REAL_MEASUREMENT_SOURCE,
    REAL_TELEMETRY_SOURCES,
    telemetry_source_stream,
)

KINETICS_MODEL_VERSION = "lacs-zfms-v1.0"
DEFAULT_MAX_INTEGRATION_GAP_HOURS = 4.0


def integrate_cumulative_lacs_release(
    points: Sequence[tuple[datetime, int, float]],
    *,
    session_started_at: datetime,
    max_gap_hours: float = DEFAULT_MAX_INTEGRATION_GAP_HOURS,
) -> float:
    """Deterministically integrate 24h LACS release rate (% / 24h) over real elapsed time.

    Each entry in `points` is `(assessed_at, row_id, lacs_release_rate_pct)` corresponding to
    a non-INVALID observation. Accumulation stays in full `float` precision to avoid rounding
    stall under high-frequency (e.g., 3s) sampling, and clamps strictly to `[0.0, 100.0]`.
    """
    if not points:
        return 0.0

    ordered = sorted(points, key=lambda item: (item[0], item[1]))
    total = 0.0

    first_ts, _, first_rate = ordered[0]
    dt0_hours = (first_ts - session_started_at).total_seconds() / 3600.0
    if 0.0 < dt0_hours <= max_gap_hours:
        total += first_rate * (dt0_hours / 24.0)

    prev_ts, _, prev_rate = ordered[0]
    for curr_ts, _, curr_rate in ordered[1:]:
        dt_hours = (curr_ts - prev_ts).total_seconds() / 3600.0
        if 0.0 < dt_hours <= max_gap_hours:
            total += 0.5 * (prev_rate + curr_rate) * (dt_hours / 24.0)
        prev_ts = curr_ts
        prev_rate = curr_rate

    return min(100.0, max(0.0, total))


async def resolve_wound_current_stage(
    session: AsyncSession,
    wound: Wound,
) -> str:
    """Resolve authoritative `wound.current_stage` from latest measurement vs ACTIVE kinetics.

    Follows strict provenance isolation:
    - Real `CLINICIAN_ENTRY` measurements always take precedence over `SIMULATOR` measurements
      (simulator measurements are considered only when neither `CLINICIAN_ENTRY` measurements nor
      real hardware telemetry exist).
    - Active session kinetics only consider real telemetry readings when any real telemetry exists
      in the active session.
    - Newer timestamp wins; when `latest_measurement.measured_at >= latest_kinetics.assessed_at`,
      clinician macroscopic measurement (`stage_label`) takes precedence over model inference.
    """
    now = now_mysql_naive()
    active_session_id = await session.scalar(
        select(MonitoringSession.id)
        .where(
            MonitoringSession.wound_id == wound.id,
            MonitoringSession.status == "ACTIVE",
        )
        .limit(1)
    )

    session_has_real_telemetry = False
    latest_kinetics: KineticsAssessment | None = None
    if active_session_id is not None:
        real_reading_id = await session.scalar(
            select(SensorReading.id)
            .where(
                SensorReading.session_id == active_session_id,
                SensorReading.recorded_at <= now,
                SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
            )
            .limit(1)
        )
        session_has_real_telemetry = real_reading_id is not None

        kin_stmt = (
            select(KineticsAssessment)
            .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
            .where(
                KineticsAssessment.session_id == active_session_id,
                KineticsAssessment.assessed_at <= now,
                SensorReading.recorded_at <= now,
            )
        )
        if session_has_real_telemetry:
            kin_stmt = kin_stmt.where(SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES))
        latest_kinetics = await session.scalar(
            kin_stmt.order_by(
                KineticsAssessment.assessed_at.desc(), KineticsAssessment.id.desc()
            ).limit(1)
        )

    latest_measurement = await session.scalar(
        select(WoundMeasurement)
        .where(
            WoundMeasurement.wound_id == wound.id,
            WoundMeasurement.measured_at <= now,
            WoundMeasurement.data_source == REAL_MEASUREMENT_SOURCE,
        )
        .order_by(WoundMeasurement.measured_at.desc(), WoundMeasurement.id.desc())
        .limit(1)
    )
    if latest_measurement is None and not session_has_real_telemetry:
        latest_measurement = await session.scalar(
            select(WoundMeasurement)
            .where(WoundMeasurement.wound_id == wound.id, WoundMeasurement.measured_at <= now)
            .order_by(WoundMeasurement.measured_at.desc(), WoundMeasurement.id.desc())
            .limit(1)
        )

    if latest_measurement is not None and latest_kinetics is not None:
        if latest_measurement.measured_at >= latest_kinetics.assessed_at:
            resolved = latest_measurement.stage_label
        else:
            resolved = latest_kinetics.wound_stage
    elif latest_measurement is not None:
        resolved = latest_measurement.stage_label
    elif latest_kinetics is not None:
        resolved = latest_kinetics.wound_stage
    else:
        resolved = wound.current_stage

    wound.current_stage = resolved
    return resolved


def compute_lacs_zfms_kinetics(
    *,
    ph_value: float,
    ros_umol: float,
    glucose_mmol: float,
    temp_c: float,
    humidity_pct: float,
    conductivity_ms: float,
) -> dict[str, float | int | str]:
    """Compute 4% LACS tri-responsive release rate, ZFMs POD/SOD activity, stage, and risk score."""
    # pH stress factor: alkaline chronic infection (>7.2) or acute acidic shift (<6.2)
    if ph_value > 7.2:
        ph_factor = min(1.0, (ph_value - 7.2) / 1.3)
    elif ph_value < 6.2:
        ph_factor = min(1.0, (6.2 - ph_value) / 1.2)
    else:
        ph_factor = 0.0

    # ROS stress factor: normal <50 μmol/L, infection surge up to 500 μmol/L
    ros_factor = min(1.0, max(0.0, (ros_umol - 50.0) / 350.0))

    # Hyperglycemia stress factor: normal <=7.8 mmol/L, severe up to 22.2 mmol/L
    glucose_factor = min(1.0, max(0.0, (glucose_mmol - 7.8) / 14.4))

    # Combined tri-responsive stimulus (0..1)
    stimulus = 0.40 * ph_factor + 0.35 * ros_factor + 0.25 * glucose_factor

    # 4% LACS 24h release rate: 26.5% physiological baseline up to 86.3% burst release
    lacs_release_rate_pct = round(min(86.3, 26.5 + 59.8 * stimulus), 1)

    # ZFMs dual-enzyme switching: POD dominates in infection/high-ROS; SOD dominates in repair
    zfms_pod_activity = round(
        min(
            98.5,
            max(12.0, 20.0 + 78.5 * (0.48 * ros_factor + 0.37 * ph_factor + 0.15 * glucose_factor)),
        ),
        1,
    )
    zfms_sod_activity = round(
        min(
            96.0,
            max(18.0, 88.0 - 44.0 * ph_factor - 26.0 * ros_factor + 8.0 * (1.0 - glucose_factor)),
        ),
        1,
    )

    # Multi-metric clinical risk score (0-100) aligned with METRIC_REGISTRY bounds
    temp_spec = METRIC_REGISTRY["temp"]
    hum_spec = METRIC_REGISTRY["humidity"]
    cond_spec = METRIC_REGISTRY["conductivity"]

    temp_risk = 0.0
    if temp_spec.warning_high is not None and temp_c > temp_spec.normal_max:
        temp_risk = min(1.0, (temp_c - temp_spec.normal_max) / 1.5)
    elif temp_c < temp_spec.normal_min:
        temp_risk = min(1.0, (temp_spec.normal_min - temp_c) / 2.0)

    hum_risk = 0.0
    if humidity_pct > hum_spec.normal_max:
        hum_risk = min(1.0, (humidity_pct - hum_spec.normal_max) / 20.0)
    elif humidity_pct < hum_spec.normal_min:
        hum_risk = min(1.0, (hum_spec.normal_min - humidity_pct) / 25.0)

    cond_risk = (
        min(1.0, max(0.0, (conductivity_ms - cond_spec.normal_max) / 8.0))
        if conductivity_ms > cond_spec.normal_max
        else 0.0
    )

    weighted_risk = (
        0.28 * ph_factor
        + 0.28 * ros_factor
        + 0.16 * glucose_factor
        + 0.14 * temp_risk
        + 0.07 * hum_risk
        + 0.07 * cond_risk
    )
    risk_score = int(round(min(100.0, max(4.0, 8.0 + weighted_risk * 92.0))))

    # Wound stage classification
    if risk_score >= 68 or (ph_value >= 7.8 and ros_umol >= 220.0):
        wound_stage = "INFECTION"
    elif risk_score >= 40 or ros_umol >= 120.0 or ph_value >= 7.3:
        wound_stage = "INFLAMMATION"
    elif risk_score >= 20:
        wound_stage = "PROLIFERATION"
    else:
        wound_stage = "REMODELING"

    return {
        "model_version": KINETICS_MODEL_VERSION,
        "lacs_release_rate_pct": lacs_release_rate_pct,
        "zfms_pod_activity": zfms_pod_activity,
        "zfms_sod_activity": zfms_sod_activity,
        "wound_stage": wound_stage,
        "risk_score": risk_score,
    }


def _clamp_cumulative_release(value: float) -> float:
    """Clamp a LACS cumulative-release total to the contractual 0..100% range."""
    return min(100.0, max(0.0, value))


def _set_lacs_cursor(
    monitoring_session: MonitoringSession,
    *,
    source_stream: str,
    assessed_at: datetime,
    assessment_id: int,
    release_rate_pct: float,
) -> None:
    monitoring_session.lacs_integral_source_mode = telemetry_source_stream(source_stream)
    monitoring_session.lacs_last_assessed_at = assessed_at
    monitoring_session.lacs_last_assessment_id = assessment_id
    monitoring_session.lacs_last_release_rate_pct = release_rate_pct


def _clear_lacs_cursor(monitoring_session: MonitoringSession) -> None:
    monitoring_session.lacs_integral_source_mode = ""
    monitoring_session.lacs_last_assessed_at = None
    monitoring_session.lacs_last_assessment_id = None
    monitoring_session.lacs_last_release_rate_pct = None


async def _has_kinetics_point(
    session: AsyncSession,
    session_id: int,
    source_stream: str,
    *,
    exclude_assessment_id: int | None = None,
) -> bool:
    """Return whether this session already has a kinetics point in the given stream (LIMIT 1)."""
    stmt = (
        select(KineticsAssessment.id)
        .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
        .where(
            KineticsAssessment.session_id == session_id,
            KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
            SensorReading.source_stream == telemetry_source_stream(source_stream),
        )
        .limit(1)
    )
    if exclude_assessment_id is not None:
        stmt = stmt.where(KineticsAssessment.id != exclude_assessment_id)
    return await session.scalar(stmt) is not None


async def _recalibrate_cumulative_lacs_release(
    session: AsyncSession,
    monitoring_session: MonitoringSession,
) -> None:
    """Deterministic audited fallback: aggregate the authoritative stream and sync the cursor."""
    rows = (
        await session.execute(
            select(
                KineticsAssessment.assessed_at,
                KineticsAssessment.id,
                KineticsAssessment.lacs_release_rate_pct,
                SensorReading.data_source,
            )
            .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
            .where(
                KineticsAssessment.session_id == monitoring_session.id,
                KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
            )
            .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
        )
    ).all()
    authoritative_stream = (
        "CLINICAL"
        if any(telemetry_source_stream(str(row[3])) == "CLINICAL" for row in rows)
        else "SIMULATOR"
    )
    points: list[tuple[datetime, int, float]] = [
        (row[0], int(row[1]), float(row[2]))
        for row in rows
        if telemetry_source_stream(str(row[3])) == authoritative_stream
    ]
    monitoring_session.cumulative_lacs_release_pct = _clamp_cumulative_release(
        integrate_cumulative_lacs_release(
            points,
            session_started_at=monitoring_session.started_at,
        )
    )
    if not points:
        _clear_lacs_cursor(monitoring_session)
        return
    last_at, last_id, last_rate = max(points, key=lambda point: (point[0], point[1]))
    _set_lacs_cursor(
        monitoring_session,
        source_stream=authoritative_stream,
        assessed_at=last_at,
        assessment_id=last_id,
        release_rate_pct=last_rate,
    )


async def _update_cumulative_lacs_release(
    session: AsyncSession,
    reading: SensorReading,
    assessment: KineticsAssessment,
    monitoring_session: MonitoringSession,
) -> bool:
    """Update the cumulative LACS integral O(1) using the persisted cursor.

    Returns False when a SIMULATOR frame is isolated by an existing clinical context, so
    callers must also leave the authoritative wound stage untouched.
    """
    stream = telemetry_source_stream(reading.data_source)
    cursor_mode = (monitoring_session.lacs_integral_source_mode or "").upper()
    cursor_valid = (
        monitoring_session.lacs_last_assessed_at is not None
        and monitoring_session.lacs_last_assessment_id is not None
        and monitoring_session.lacs_last_release_rate_pct is not None
    )

    if stream == "SIMULATOR":
        if cursor_mode == "CLINICAL":
            return False
        if await _has_kinetics_point(
            session,
            monitoring_session.id,
            "CLINICAL",
            exclude_assessment_id=int(assessment.id),
        ):
            return False

    assessed_at = assessment.assessed_at
    assessment_id = int(assessment.id)
    rate = float(assessment.lacs_release_rate_pct)

    if cursor_valid and cursor_mode == stream:
        last_at = monitoring_session.lacs_last_assessed_at
        last_id = int(monitoring_session.lacs_last_assessment_id or 0)
        last_rate = float(monitoring_session.lacs_last_release_rate_pct or 0.0)
        assert last_at is not None
        if (assessed_at, assessment_id) > (last_at, last_id):
            dt_hours = (assessed_at - last_at).total_seconds() / 3600.0
            if 0.0 < dt_hours <= DEFAULT_MAX_INTEGRATION_GAP_HOURS:
                increment = 0.5 * (last_rate + rate) * (dt_hours / 24.0)
                monitoring_session.cumulative_lacs_release_pct = _clamp_cumulative_release(
                    monitoring_session.cumulative_lacs_release_pct + increment
                )
            _set_lacs_cursor(
                monitoring_session,
                source_stream=stream,
                assessed_at=assessed_at,
                assessment_id=assessment_id,
                release_rate_pct=rate,
            )
            return True
        await _recalibrate_cumulative_lacs_release(session, monitoring_session)
        return True

    has_prior_same_stream = await _has_kinetics_point(
        session,
        monitoring_session.id,
        stream,
        exclude_assessment_id=assessment_id,
    )
    if not has_prior_same_stream:
        dt0_hours = (assessed_at - monitoring_session.started_at).total_seconds() / 3600.0
        initial = (
            rate * (dt0_hours / 24.0)
            if 0.0 < dt0_hours <= DEFAULT_MAX_INTEGRATION_GAP_HOURS
            else 0.0
        )
        monitoring_session.cumulative_lacs_release_pct = _clamp_cumulative_release(initial)
        _set_lacs_cursor(
            monitoring_session,
            source_stream=stream,
            assessed_at=assessed_at,
            assessment_id=assessment_id,
            release_rate_pct=rate,
        )
        return True

    await _recalibrate_cumulative_lacs_release(session, monitoring_session)
    return True


async def run_kinetics_assessment(
    session: AsyncSession,
    reading: SensorReading,
    monitoring_session: MonitoringSession,
    wound: Wound,
    *,
    update_wound_stage: bool = True,
) -> KineticsAssessment | None:
    """Infer versioned LACS/ZFMs kinetics for non-INVALID readings and update cumulative release."""
    if reading.quality_status == "INVALID":
        return None

    computed = compute_lacs_zfms_kinetics(
        ph_value=reading.ph_value,
        ros_umol=reading.ros_umol,
        glucose_mmol=reading.glucose_mmol,
        temp_c=reading.temp_c,
        humidity_pct=reading.humidity_pct,
        conductivity_ms=reading.conductivity_ms,
    )

    assessment = KineticsAssessment(
        reading_id=reading.id,
        session_id=monitoring_session.id,
        model_version=str(computed["model_version"]),
        lacs_release_rate_pct=float(computed["lacs_release_rate_pct"]),
        zfms_pod_activity=float(computed["zfms_pod_activity"]),
        zfms_sod_activity=float(computed["zfms_sod_activity"]),
        wound_stage=str(computed["wound_stage"]),
        risk_score=int(computed["risk_score"]),
        assessed_at=reading.recorded_at,
    )
    session.add(assessment)
    await session.flush()

    may_update_clinical_state = await _update_cumulative_lacs_release(
        session, reading, assessment, monitoring_session
    )

    if may_update_clinical_state and update_wound_stage and monitoring_session.status == "ACTIVE":
        await resolve_wound_current_stage(session, wound)

    await session.flush()
    return assessment
