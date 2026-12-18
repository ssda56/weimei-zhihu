"""Consumer 3: Versioned LACS (4% grafting) tri-responsive & ZFMs POD/SOD analytics engine."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import METRIC_REGISTRY
from app.models import KineticsAssessment, MonitoringSession, SensorReading, Wound

KINETICS_MODEL_VERSION = "lacs-zfms-v1.0"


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

    # Integrate cumulative LACS release monotonically (bounded at 100%)
    increment = round(assessment.lacs_release_rate_pct * 0.025, 2)
    monitoring_session.cumulative_lacs_release_pct = min(
        100.0,
        round(monitoring_session.cumulative_lacs_release_pct + increment, 2),
    )
    if update_wound_stage:
        wound.current_stage = assessment.wound_stage

    await session.flush()
    return assessment
