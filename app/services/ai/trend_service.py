"""Branch 1: Microenvironment trend analysis & care-event temporal association service."""

import math
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import METRIC_REGISTRY
from app.models import CareEvent, MonitoringSession, SensorReading
from app.models.base import now_mysql_naive
from app.services.data_provenance import (
    REAL_TELEMETRY_SOURCES,
    SIMULATOR_SOURCE,
    SourcePolicy,
    resolve_telemetry_context,
)

METRIC_TO_ATTR: dict[str, str] = {
    "ph": "ph_value",
    "ros": "ros_umol",
    "glucose": "glucose_mmol",
    "temp": "temp_c",
    "humidity": "humidity_pct",
    "conductivity": "conductivity_ms",
}


class MetricTrendStat(BaseModel):
    """Statistical summary for one biomarker over the analysis window."""

    metric_key: str
    label: str
    unit: str
    latest: float
    mean: float
    min_val: float
    max_val: float
    std_dev: float
    slope_per_hour: float
    direction: str  # rising | falling | stable
    abnormal_level: str  # normal | warning | critical


class CareEventTemporalAssociation(BaseModel):
    """Objective pre/post metric comparison around a care event (temporal association only)."""

    event_id: int
    event_type: str
    title: str
    occurred_at: datetime
    pre_count: int
    post_count: int
    metric_deltas: dict[str, float] = Field(default_factory=dict)
    association_note: str


class TrendAnalysisResult(BaseModel):
    """Aggregated Branch 1 output fed into GroundTruth and ECharts builder."""

    wound_id: int
    time_window_hours: int
    valid_count: int
    suspect_count: int
    invalid_excluded_count: int
    recent_24h_valid_count: int
    span_hours: float
    latest_recorded_at: datetime | None = None
    latest_data_source: str = "SIMULATOR"
    context_mode: str = "EMPTY"
    source_breakdown: dict[str, int] = Field(default_factory=dict)
    real_valid_count: int = 0
    simulated_excluded_count: int = 0
    has_mixed_sources: bool = False
    metrics: dict[str, MetricTrendStat] = Field(default_factory=dict)
    temporal_associations: list[CareEventTemporalAssociation] = Field(default_factory=list)
    series_points: list[dict[str, Any]] = Field(default_factory=list)


def _linear_slope_per_hour(timestamps: list[datetime], values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    t0 = timestamps[0]
    xs = [(ts - t0).total_seconds() / 3600.0 for ts in timestamps]
    mean_x = sum(xs) / n
    mean_y = sum(values) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 1e-9:
        return 0.0
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values, strict=True))
    return num / denom


def _classify_abnormality(metric_key: str, value: float) -> str:
    spec = METRIC_REGISTRY[metric_key]
    if (spec.critical_high is not None and value >= spec.critical_high) or (
        spec.critical_low is not None and value <= spec.critical_low
    ):
        return "critical"
    if (spec.warning_high is not None and value >= spec.warning_high) or (
        spec.warning_low is not None and value <= spec.warning_low
    ):
        return "warning"
    return "normal"


async def analyze_wound_trends(
    session: AsyncSession,
    *,
    wound_id: int,
    time_window_hours: int = 48,
    source_policy: SourcePolicy = "auto",
) -> TrendAnalysisResult:
    """Analyze non-INVALID sensor readings and care-event temporal associations for a wound."""
    session_ids = list(
        (
            await session.scalars(
                select(MonitoringSession.id).where(MonitoringSession.wound_id == wound_id)
            )
        ).all()
    )
    if not session_ids:
        empty_mode, _ = resolve_telemetry_context([], policy=source_policy)
        return TrendAnalysisResult(
            wound_id=wound_id,
            time_window_hours=time_window_hours,
            valid_count=0,
            suspect_count=0,
            invalid_excluded_count=0,
            recent_24h_valid_count=0,
            span_hours=0.0,
            context_mode=empty_mode,
        )

    now = now_mysql_naive()
    cutoff = now - timedelta(hours=time_window_hours)
    cutoff_24h = now - timedelta(hours=24)

    query_lower = min(cutoff, cutoff_24h)
    # A wider chart must not switch a wound with clinical history to/from demo
    # evidence. Resolve historical source presence in the same SQL round trip.
    clinical_source = (
        select(SensorReading.data_source)
        .where(
            SensorReading.session_id.in_(session_ids),
            SensorReading.recorded_at <= now,
            SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
        )
        .correlate(None)
        .limit(1)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(SensorReading, clinical_source)
            .where(
                SensorReading.session_id.in_(session_ids),
                SensorReading.recorded_at.between(query_lower, now),
            )
            .order_by(SensorReading.recorded_at.asc(), SensorReading.id.asc())
        )
    ).all()
    all_readings = [row[0] for row in rows]
    display_readings = [r for r in all_readings if r.recorded_at >= cutoff]
    sources = {r.data_source.upper() for r in all_readings}
    if rows and rows[0][1] is not None:
        sources.add(rows[0][1])
    context_mode, allowed_sources = resolve_telemetry_context(sources, policy=source_policy)

    source_breakdown: dict[str, int] = {}
    for r in display_readings:
        src = r.data_source.upper()
        source_breakdown[src] = source_breakdown.get(src, 0) + 1

    has_real_any = any(src in REAL_TELEMETRY_SOURCES for src in source_breakdown)
    has_sim_any = SIMULATOR_SOURCE in source_breakdown
    has_mixed_sources = has_real_any and has_sim_any

    scoped_readings = [r for r in display_readings if r.data_source.upper() in allowed_sources]
    simulated_excluded_count = sum(
        1
        for r in display_readings
        if r.data_source.upper() == SIMULATOR_SOURCE and SIMULATOR_SOURCE not in allowed_sources
    )

    usable = [r for r in scoped_readings if r.quality_status != "INVALID"]
    invalid_cnt = len(scoped_readings) - len(usable)
    valid_cnt = sum(1 for r in usable if r.quality_status == "VALID")
    real_valid_cnt = sum(
        1
        for r in usable
        if r.quality_status == "VALID" and r.data_source.upper() in REAL_TELEMETRY_SOURCES
    )
    suspect_cnt = sum(1 for r in usable if r.quality_status == "SUSPECT")
    recent_24h_valid = sum(
        1
        for r in all_readings
        if r.data_source.upper() in allowed_sources
        and r.quality_status == "VALID"
        and cutoff_24h <= r.recorded_at <= now
    )

    span_hours = (
        round((usable[-1].recorded_at - usable[0].recorded_at).total_seconds() / 3600.0, 2)
        if len(usable) >= 2
        else 0.0
    )

    metrics_stats: dict[str, MetricTrendStat] = {}
    if usable:
        timestamps = [r.recorded_at for r in usable]
        for key, spec in METRIC_REGISTRY.items():
            attr = METRIC_TO_ATTR[key]
            vals = [float(getattr(r, attr)) for r in usable]
            mean_v = sum(vals) / len(vals)
            var = sum((v - mean_v) ** 2 for v in vals) / len(vals)
            slope = _linear_slope_per_hour(timestamps, vals)
            slope_eps = max(0.005, (spec.normal_max - spec.normal_min) * 0.004)
            if slope > slope_eps:
                direction = "rising"
            elif slope < -slope_eps:
                direction = "falling"
            else:
                direction = "stable"

            latest_val = round(vals[-1], spec.precision)
            metrics_stats[key] = MetricTrendStat(
                metric_key=key,
                label=spec.label,
                unit=spec.unit,
                latest=latest_val,
                mean=round(mean_v, spec.precision),
                min_val=round(min(vals), spec.precision),
                max_val=round(max(vals), spec.precision),
                std_dev=round(math.sqrt(var), spec.precision),
                slope_per_hour=round(slope, 4),
                direction=direction,
                abnormal_level=_classify_abnormality(key, latest_val),
            )

    # Pre/post temporal association with clinical care events (explicitly non-causal wording)
    events = list(
        (
            await session.scalars(
                select(CareEvent)
                .where(
                    CareEvent.wound_id == wound_id,
                    CareEvent.occurred_at.between(cutoff, now),
                )
                .order_by(CareEvent.occurred_at.asc())
            )
        ).all()
    )

    associations: list[CareEventTemporalAssociation] = []
    for ev in events:
        pre = [
            r
            for r in usable
            if ev.occurred_at - timedelta(hours=12) <= r.recorded_at < ev.occurred_at
        ]
        post = [
            r
            for r in usable
            if ev.occurred_at < r.recorded_at <= ev.occurred_at + timedelta(hours=12)
        ]
        if not pre or not post:
            continue

        deltas: dict[str, float] = {}
        notes: list[str] = []
        for key in ("ph", "ros", "temp"):
            spec = METRIC_REGISTRY[key]
            attr = METRIC_TO_ATTR[key]
            pre_mean = sum(float(getattr(r, attr)) for r in pre) / len(pre)
            post_mean = sum(float(getattr(r, attr)) for r in post) / len(post)
            delta = round(post_mean - pre_mean, spec.precision)
            deltas[key] = delta
            sign = "+" if delta > 0 else ""
            notes.append(f"{spec.label} {sign}{delta}{spec.unit}")

        associations.append(
            CareEventTemporalAssociation(
                event_id=ev.id,
                event_type=ev.event_type,
                title=ev.title,
                occurred_at=ev.occurred_at,
                pre_count=len(pre),
                post_count=len(post),
                metric_deltas=deltas,
                association_note=(
                    f"事件「{ev.title}」前后 12h 呈现时间关联（非因果证明）：" + "，".join(notes)
                ),
            )
        )

    # Preserve INVALID readings as nulls so ECharts enforces `connectNulls: false`!
    series_points: list[dict[str, Any]] = []
    for r in scoped_readings[-96:]:
        is_inv = r.quality_status == "INVALID"
        series_points.append(
            {
                "recorded_at": r.recorded_at.strftime("%m-%d %H:%M"),
                "data_source": r.data_source,
                "quality_status": r.quality_status,
                "ph": None if is_inv else r.ph_value,
                "ros": None if is_inv else r.ros_umol,
                "glucose": None if is_inv else r.glucose_mmol,
                "temp": None if is_inv else r.temp_c,
                "humidity": None if is_inv else r.humidity_pct,
                "conductivity": None if is_inv else r.conductivity_ms,
            }
        )

    return TrendAnalysisResult(
        wound_id=wound_id,
        time_window_hours=time_window_hours,
        valid_count=valid_cnt,
        suspect_count=suspect_cnt,
        invalid_excluded_count=invalid_cnt,
        recent_24h_valid_count=recent_24h_valid,
        span_hours=span_hours,
        latest_recorded_at=usable[-1].recorded_at if usable else None,
        latest_data_source=usable[-1].data_source if usable else "SIMULATOR",
        context_mode=context_mode,
        source_breakdown=source_breakdown,
        real_valid_count=real_valid_cnt,
        simulated_excluded_count=simulated_excluded_count,
        has_mixed_sources=has_mixed_sources,
        metrics=metrics_stats,
        temporal_associations=associations,
        series_points=series_points,
    )
