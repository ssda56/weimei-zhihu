"""Branch 2: Longitudinal wound healing assessment & LACS/ZFMs kinetics summary."""

import math
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    KineticsAssessment,
    MonitoringSession,
    Patch,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.services.data_provenance import (
    SIMULATOR_SOURCE,
    SourcePolicy,
    resolve_measurement_context,
    resolve_series_provenance,
    resolve_telemetry_context,
)

ForecastStatus = Literal[
    "ELIGIBLE", "INSUFFICIENT_DATA", "ZERO_AREA_PENDING_CONFIRMATION", "NON_DECREASING_AREA"
]


class HealingAssessmentResult(BaseModel):
    """Structured Branch 2 output covering area measurements, kinetics, and sufficiency."""

    wound_id: int
    wound_code: str
    wound_type: str
    wound_site: str
    current_stage: str
    initial_area_cm2: float
    latest_area_cm2: float | None = None
    latest_measured_at: datetime | None = None
    area_change_pct: float | None = None
    area_slope_cm2_per_day: float | None = None
    measurement_count: int = 0
    measurement_span_hours: float = 0.0
    forecast_eligible: bool = False
    forecast_status: ForecastStatus = "INSUFFICIENT_DATA"
    predicted_healing_days: float | None = None
    predicted_healing_range_days: tuple[float, float] | None = None
    missing_sufficiency_items: list[str] = Field(default_factory=list)
    model_version: str = "lacs-zfms-v1.0"
    active_session_id: int | None = None
    patch_sn: str | None = None
    lacs_grafting_pct: float = 4.0
    zfms_loading_ug_ml: float = 150.0
    cumulative_lacs_release_pct: float = 0.0
    latest_lacs_release_rate_pct: float | None = None
    latest_zfms_pod_activity: float | None = None
    latest_zfms_sod_activity: float | None = None
    latest_risk_score: int | None = None
    latest_kinetics_assessed_at: datetime | None = None
    lacs_release_advice: str = ""
    context_mode: str = "EMPTY"
    measurement_source_breakdown: dict[str, int] = Field(default_factory=dict)
    measurement_provenance: str = "MANUAL_ENTRY"
    kinetics_source_breakdown: dict[str, int] = Field(default_factory=dict)
    simulated_measurements_excluded: int = 0
    kinetics_series: list[dict[str, Any]] = Field(default_factory=list)
    measurement_series: list[dict[str, Any]] = Field(default_factory=list)


async def analyze_wound_healing(
    session: AsyncSession,
    *,
    wound_id: int,
    recent_24h_valid_readings: int | None = None,
    source_policy: SourcePolicy = "auto",
) -> HealingAssessmentResult:
    """Assess individual longitudinal wound area trajectory and LACS/ZFMs release state."""
    wound = await session.scalar(select(Wound).where(Wound.id == wound_id))
    if wound is None:
        raise ValueError(f"Wound {wound_id} not found")

    now = now_mysql_naive()
    all_measurements = list(
        (
            await session.scalars(
                select(WoundMeasurement)
                .where(WoundMeasurement.wound_id == wound.id, WoundMeasurement.measured_at <= now)
                .order_by(WoundMeasurement.measured_at.asc(), WoundMeasurement.id.asc())
            )
        ).all()
    )
    measurement_source_breakdown: dict[str, int] = {}
    for m in all_measurements:
        src = m.data_source.upper()
        measurement_source_breakdown[src] = measurement_source_breakdown.get(src, 0) + 1

    meas_mode, allowed_meas_sources = resolve_measurement_context(
        measurement_source_breakdown.keys(), policy=source_policy
    )
    measurements = [m for m in all_measurements if m.data_source.upper() in allowed_meas_sources]
    simulated_measurements_excluded = sum(
        1
        for m in all_measurements
        if m.data_source.upper() == SIMULATOR_SOURCE
        and SIMULATOR_SOURCE not in allowed_meas_sources
    )
    measurement_provenance = resolve_series_provenance(
        [m.data_source for m in measurements], is_measurement=True
    )

    active_sess = await session.scalar(
        select(MonitoringSession)
        .where(MonitoringSession.wound_id == wound.id, MonitoringSession.status == "ACTIVE")
        .order_by(desc(MonitoringSession.started_at))
        .limit(1)
    )

    patch: Patch | None = None
    kinetics_rows: list[KineticsAssessment] = []
    kinetics_source_breakdown: dict[str, int] = {}
    kin_mode = "EMPTY"
    if active_sess is not None:
        patch = await session.scalar(select(Patch).where(Patch.id == active_sess.patch_id))
        kin_joined = (
            await session.execute(
                select(KineticsAssessment, SensorReading.data_source)
                .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
                .where(
                    KineticsAssessment.session_id == active_sess.id,
                    KineticsAssessment.assessed_at <= now,
                    SensorReading.recorded_at <= now,
                )
                .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
            )
        ).all()
        for _kin, src_raw in kin_joined:
            src = str(src_raw).upper()
            kinetics_source_breakdown[src] = kinetics_source_breakdown.get(src, 0) + 1

        kin_mode, allowed_kin_sources = resolve_telemetry_context(
            kinetics_source_breakdown.keys(), policy=source_policy
        )
        kinetics_rows = [
            kin for kin, src_raw in kin_joined if str(src_raw).upper() in allowed_kin_sources
        ]

    if kin_mode != "EMPTY":
        context_mode = kin_mode
    elif meas_mode != "EMPTY":
        context_mode = meas_mode
    else:
        context_mode = "CLINICAL" if source_policy == "real_only" else "EMPTY"

    latest_kin = kinetics_rows[-1] if kinetics_rows else None
    measurement_count = len(measurements)
    raw_span_seconds = (
        (measurements[-1].measured_at - measurements[0].measured_at).total_seconds()
        if measurement_count >= 2
        else 0.0
    )
    raw_span_hours = raw_span_seconds / 3600.0
    sufficient_span = raw_span_seconds >= 24 * 3600
    span_hours = (
        round(raw_span_hours, 1) if sufficient_span else math.floor(raw_span_hours * 10) / 10
    )

    latest_area = measurements[-1].area_cm2 if measurements else None
    latest_meas_at = measurements[-1].measured_at if measurements else None
    area_change_pct: float | None = None
    if latest_area is not None and wound.initial_area_cm2 > 0:
        area_change_pct = round(
            ((latest_area - wound.initial_area_cm2) / wound.initial_area_cm2) * 100.0, 1
        )

    # Individual linear area regression (cm^2/day) — never applies fixed -40% study shortcuts!
    slope_per_day: float | None = None
    if sufficient_span:
        t0 = measurements[0].measured_at
        xs = [(m.measured_at - t0).total_seconds() / 86400.0 for m in measurements]
        ys = [m.area_cm2 for m in measurements]
        mean_x = sum(xs) / len(xs)
        mean_y = sum(ys) / len(ys)
        denom = sum((x - mean_x) ** 2 for x in xs)
        if denom > 1e-9:
            slope_per_day = round(
                sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / denom,
                3,
            )

    missing_items: list[str] = []
    if measurement_count < 2:
        missing_items.append("创面宏观测量随访记录不足 2 次（当前无法进行个体面积衰减拟合）")
    elif not sufficient_span:
        missing_items.append("创面测量时间跨度不足 24 小时（需至少间隔 24h 的纵向随访测量）")

    if recent_24h_valid_readings is not None and recent_24h_valid_readings < 3:
        missing_items.append(
            f"近 24 小时有效 (VALID) 遥测样本不足 3 条（当前仅 {recent_24h_valid_readings} 条）"
        )

    forecast_eligible = len(missing_items) == 0
    predicted_days: float | None = None
    predicted_range: tuple[float, float] | None = None
    forecast_status: ForecastStatus = "INSUFFICIENT_DATA"
    if forecast_eligible and latest_area is not None:
        if latest_area <= 0:
            forecast_status = "ZERO_AREA_PENDING_CONFIRMATION"
        elif slope_per_day is None or slope_per_day >= -0.02:
            forecast_status = "NON_DECREASING_AREA"
        else:
            forecast_status = "ELIGIBLE"
            raw_days = latest_area / abs(slope_per_day)
            predicted_days = round(min(120.0, max(2.0, raw_days)), 1)
            predicted_range = (
                round(max(1.0, predicted_days * 0.8), 1),
                round(min(150.0, predicted_days * 1.25), 1),
            )

    # Generate objective LACS release observation note
    if latest_kin is None:
        release_advice = "当前暂无有效动力学推演记录，建议待有效遥测接入后复核 4% LACS 释药状态。"
    elif latest_kin.lacs_release_rate_pct >= 65.0:
        release_advice = (
            "当前 4% LACS 处于高响应释药态"
            f"（模型估算速率 {latest_kin.lacs_release_rate_pct:.1f}%，"
            f"ZFMs POD {latest_kin.zfms_pod_activity:.1f} / "
            f"SOD {latest_kin.zfms_sod_activity:.1f}），"
            "建议临床密切复核感染指标与敷料剩余有效时长。"
        )
    elif latest_kin.lacs_release_rate_pct >= 40.0:
        release_advice = (
            "当前 4% LACS 处于中度应激释药态"
            f"（模型估算速率 {latest_kin.lacs_release_rate_pct:.1f}%），"
            "建议持续观察 pH/ROS 回落趋势及医嘱换药计划。"
        )
    else:
        release_advice = (
            "当前 4% LACS 维持生理态温和缓释"
            f"（模型估算速率 {latest_kin.lacs_release_rate_pct:.1f}%，"
            f"ZFMs SOD 清除活性 {latest_kin.zfms_sod_activity:.1f}），"
            "建议按常规医嘱随访。"
        )

    kinetics_series = [
        {
            "assessed_at": k.assessed_at.strftime("%m-%d %H:%M"),
            "lacs_release_rate_pct": k.lacs_release_rate_pct,
            "zfms_pod_activity": k.zfms_pod_activity,
            "zfms_sod_activity": k.zfms_sod_activity,
            "risk_score": k.risk_score,
        }
        for k in kinetics_rows[-72:]
    ]
    measurement_series = [
        {
            "measured_at": m.measured_at.strftime("%m-%d"),
            "area_cm2": m.area_cm2,
            "granulation_pct": m.granulation_pct,
            "stage_label": m.stage_label,
        }
        for m in measurements
    ]

    return HealingAssessmentResult(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        current_stage=wound.current_stage,
        initial_area_cm2=wound.initial_area_cm2,
        latest_area_cm2=latest_area,
        latest_measured_at=latest_meas_at,
        area_change_pct=area_change_pct,
        area_slope_cm2_per_day=slope_per_day,
        measurement_count=measurement_count,
        measurement_span_hours=span_hours,
        forecast_eligible=forecast_eligible,
        forecast_status=forecast_status,
        predicted_healing_days=predicted_days,
        predicted_healing_range_days=predicted_range,
        missing_sufficiency_items=missing_items,
        model_version=latest_kin.model_version if latest_kin else "lacs-zfms-v1.0",
        active_session_id=active_sess.id if active_sess else None,
        patch_sn=patch.patch_sn if patch else None,
        lacs_grafting_pct=patch.lacs_grafting_pct if patch else 4.0,
        zfms_loading_ug_ml=patch.zfms_loading_ug_ml if patch else 150.0,
        cumulative_lacs_release_pct=(
            round(active_sess.cumulative_lacs_release_pct, 2) if active_sess else 0.0
        ),
        latest_lacs_release_rate_pct=latest_kin.lacs_release_rate_pct if latest_kin else None,
        latest_zfms_pod_activity=latest_kin.zfms_pod_activity if latest_kin else None,
        latest_zfms_sod_activity=latest_kin.zfms_sod_activity if latest_kin else None,
        latest_risk_score=latest_kin.risk_score if latest_kin else None,
        latest_kinetics_assessed_at=latest_kin.assessed_at if latest_kin else None,
        lacs_release_advice=release_advice,
        context_mode=context_mode,
        measurement_source_breakdown=measurement_source_breakdown,
        measurement_provenance=measurement_provenance,
        kinetics_source_breakdown=kinetics_source_breakdown,
        simulated_measurements_excluded=simulated_measurements_excluded,
        kinetics_series=kinetics_series,
        measurement_series=measurement_series,
    )
