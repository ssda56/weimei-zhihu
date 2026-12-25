"""Fast, exact AI-readiness snapshots for read-only demo management views.

The full AI pipeline needs chart series and kinetic history. The demo overview only
needs aggregate readiness gates, so this module loads counts, timestamps, the few
longitudinal measurements and the latest allowed kinetic row. It still projects
through the shared sufficiency evaluator; no clinical rule is duplicated.
"""

import math
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import and_, case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.metrics import METRIC_REGISTRY
from app.models import (
    CareEvent,
    KineticsAssessment,
    MonitoringSession,
    Patient,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.schemas.demo import DemoAIReadiness
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.sufficiency import (
    DEMO_INIT_NOTES_PREFIX,
    evaluate_wound_readiness,
    reconcile_forecast_eligibility,
)
from app.services.ai.trend_service import (
    CareEventTemporalAssociation,
    MetricTrendStat,
    TrendAnalysisResult,
)
from app.services.data_provenance import (
    REAL_TELEMETRY_SOURCES,
    SourcePolicy,
    resolve_measurement_context,
    resolve_telemetry_context,
)
from app.services.rag import retrieve_evidence
from app.services.rag.schemas import LiteratureEvidence

_READINESS_QUERY = {
    "DIABETIC_FOOT": "糖尿病足 创面 pH ROS 感染 愈合 ZFMs LACS 面积",
    "POST_OP_SSI": "术后切口 感染 微环境 愈合 面积 ZFMs LACS",
    "PRESSURE_ULCER": "压疮 压力性损伤 创面 微环境 愈合 ZFMs LACS",
    "DRUG_RESISTANT": "耐药菌 MRSA 创面 ZFMs LACS 纳米酶 愈合",
}


async def _readiness_policy(session: AsyncSession, wound_id: int) -> SourcePolicy:
    """Match the full pipeline's three-condition demo provenance policy."""
    patient_is_simulated = await session.scalar(
        select(Patient.is_simulated)
        .join(Wound, Wound.patient_id == Patient.id)
        .where(Wound.id == wound_id)
    )
    if not patient_is_simulated:
        return "auto"
    has_real_telemetry = await session.scalar(
        select(SensorReading.id)
        .join(MonitoringSession, MonitoringSession.id == SensorReading.session_id)
        .where(
            MonitoringSession.wound_id == wound_id,
            SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
        )
        .limit(1)
    )
    has_initialized_followup = await session.scalar(
        select(WoundMeasurement.id)
        .where(
            WoundMeasurement.wound_id == wound_id,
            WoundMeasurement.data_source == "SIMULATOR",
            WoundMeasurement.notes.like(f"{DEMO_INIT_NOTES_PREFIX}%"),
        )
        .limit(1)
    )
    if has_real_telemetry is None and has_initialized_followup is not None:
        return "demo_sim_only"
    return "auto"


async def _trend_summary(
    session: AsyncSession,
    wound_id: int,
    policy: SourcePolicy,
    now: datetime,
) -> TrendAnalysisResult:
    session_ids = list(
        (
            await session.scalars(
                select(MonitoringSession.id).where(MonitoringSession.wound_id == wound_id)
            )
        ).all()
    )
    if not session_ids:
        return TrendAnalysisResult(
            wound_id=wound_id,
            time_window_hours=48,
            valid_count=0,
            suspect_count=0,
            invalid_excluded_count=0,
            recent_24h_valid_count=0,
            span_hours=0.0,
        )

    cutoff = now - timedelta(hours=48)
    cutoff_24h = now - timedelta(hours=24)
    window_sources = {
        str(source).upper()
        for source in (
            await session.scalars(
                select(SensorReading.data_source)
                .distinct()
                .where(
                    SensorReading.session_id.in_(session_ids),
                    SensorReading.recorded_at.between(cutoff, now),
                )
            )
        ).all()
        if source
    }
    if policy == "auto":
        has_real_history = await session.scalar(
            select(SensorReading.id)
            .where(
                SensorReading.session_id.in_(session_ids),
                SensorReading.recorded_at <= now,
                SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
            )
            .limit(1)
        )
        if has_real_history is not None:
            # resolve_telemetry_context only needs to know a real source exists.
            window_sources.add("MANUAL")
    _, allowed_sources = resolve_telemetry_context(window_sources, policy=policy)

    counts_stmt = select(
        func.count(SensorReading.id),
        func.coalesce(
            func.sum(case((SensorReading.quality_status == "VALID", 1), else_=0)),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            SensorReading.quality_status == "VALID",
                            SensorReading.recorded_at >= cutoff_24h,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
        func.max(SensorReading.recorded_at),
    ).where(
        SensorReading.session_id.in_(session_ids),
        SensorReading.recorded_at.between(cutoff, now),
        SensorReading.quality_status != "INVALID",
        func.upper(SensorReading.data_source).in_(allowed_sources),
    )
    usable_count, valid_count, recent_24h_valid, latest_recorded_at = (
        await session.execute(counts_stmt)
    ).one()
    usable_count = int(usable_count or 0)
    valid_count = int(valid_count or 0)
    recent_24h_valid = int(recent_24h_valid or 0)

    metrics: dict[str, MetricTrendStat] = {}
    if usable_count:
        for key, spec in METRIC_REGISTRY.items():
            # evaluate_wound_readiness only checks metric membership for this view.
            metrics[key] = MetricTrendStat(
                metric_key=key,
                label=spec.label,
                unit=spec.unit,
                latest=0.0,
                mean=0.0,
                min_val=0.0,
                max_val=0.0,
                std_dev=0.0,
                slope_per_hour=0.0,
                direction="stable",
                abnormal_level="normal",
            )

    associations: list[CareEventTemporalAssociation] = []
    if usable_count:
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
        base_filters = (
            SensorReading.session_id.in_(session_ids),
            SensorReading.quality_status != "INVALID",
            func.upper(SensorReading.data_source).in_(allowed_sources),
        )
        for event in events:
            pre_start = max(cutoff, event.occurred_at - timedelta(hours=12))
            has_pre = await session.scalar(
                select(SensorReading.id)
                .where(
                    *base_filters,
                    SensorReading.recorded_at >= pre_start,
                    SensorReading.recorded_at < event.occurred_at,
                )
                .limit(1)
            )
            if has_pre is None:
                continue
            post_end = min(now, event.occurred_at + timedelta(hours=12))
            has_post = await session.scalar(
                select(SensorReading.id)
                .where(
                    *base_filters,
                    SensorReading.recorded_at > event.occurred_at,
                    SensorReading.recorded_at <= post_end,
                )
                .limit(1)
            )
            if has_post is not None:
                # Any complete pair makes the readiness task READY; the overview does
                # not expose the per-event deltas, so one representative is enough.
                associations.append(
                    CareEventTemporalAssociation(
                        event_id=event.id,
                        event_type=event.event_type,
                        title=event.title,
                        occurred_at=event.occurred_at,
                        pre_count=1,
                        post_count=1,
                        metric_deltas={"ph": 0.0},
                        association_note="",
                    )
                )
                break

    return TrendAnalysisResult(
        wound_id=wound_id,
        time_window_hours=48,
        valid_count=valid_count,
        suspect_count=max(0, usable_count - valid_count),
        invalid_excluded_count=0,
        recent_24h_valid_count=recent_24h_valid,
        span_hours=0.0,
        latest_recorded_at=latest_recorded_at,
        metrics=metrics,
        temporal_associations=associations,
    )


async def _healing_summary(
    session: AsyncSession,
    wound: Wound,
    policy: SourcePolicy,
    now: datetime,
) -> HealingAssessmentResult:
    rows = (
        await session.execute(
            select(
                WoundMeasurement.measured_at,
                WoundMeasurement.area_cm2,
                WoundMeasurement.data_source,
            )
            .where(
                WoundMeasurement.wound_id == wound.id,
                WoundMeasurement.measured_at <= now,
            )
            .order_by(WoundMeasurement.measured_at.asc(), WoundMeasurement.id.asc())
        )
    ).all()
    measurement_sources = Counter(str(row[2]).upper() for row in rows)
    _, allowed_measurements = resolve_measurement_context(measurement_sources.keys(), policy=policy)
    measurements = [
        (row[0], float(row[1])) for row in rows if str(row[2]).upper() in allowed_measurements
    ]
    measurement_count = len(measurements)
    raw_span_seconds = (
        (measurements[-1][0] - measurements[0][0]).total_seconds()
        if measurement_count >= 2
        else 0.0
    )
    sufficient_span = raw_span_seconds >= 24 * 3600
    raw_span_hours = raw_span_seconds / 3600.0
    measurement_span_hours = (
        round(raw_span_hours, 1) if sufficient_span else math.floor(raw_span_hours * 10) / 10
    )
    latest_area = measurements[-1][1] if measurements else None
    slope_per_day: float | None = None
    if sufficient_span:
        t0 = measurements[0][0]
        xs = [(measured_at - t0).total_seconds() / 86400.0 for measured_at, _ in measurements]
        ys = [area for _, area in measurements]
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
    forecast_eligible = not missing_items
    predicted_days: float | None = None
    forecast_status: str = "INSUFFICIENT_DATA"
    if forecast_eligible and latest_area is not None:
        if latest_area <= 0:
            forecast_status = "ZERO_AREA_PENDING_CONFIRMATION"
        elif slope_per_day is None or slope_per_day >= -0.02:
            forecast_status = "NON_DECREASING_AREA"
        else:
            forecast_status = "ELIGIBLE"
            predicted_days = round(min(120.0, max(2.0, latest_area / abs(slope_per_day))), 1)

    active_session = await session.scalar(
        select(MonitoringSession)
        .where(
            MonitoringSession.wound_id == wound.id,
            MonitoringSession.status == "ACTIVE",
        )
        .order_by(desc(MonitoringSession.started_at))
        .limit(1)
    )
    latest_kinetics: KineticsAssessment | None = None
    if active_session is not None:
        kinetics_filters = (
            KineticsAssessment.session_id == active_session.id,
            KineticsAssessment.assessed_at <= now,
            SensorReading.recorded_at <= now,
        )
        kinetic_sources = (
            await session.scalars(
                select(SensorReading.data_source)
                .distinct()
                .select_from(KineticsAssessment)
                .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
                .where(*kinetics_filters)
            )
        ).all()
        _, allowed_kinetics = resolve_telemetry_context(kinetic_sources, policy=policy)
        latest_kinetics = await session.scalar(
            select(KineticsAssessment)
            .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
            .where(
                *kinetics_filters,
                func.upper(SensorReading.data_source).in_(allowed_kinetics),
            )
            .order_by(
                desc(KineticsAssessment.assessed_at),
                desc(KineticsAssessment.id),
            )
            .limit(1)
        )

    return HealingAssessmentResult(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        current_stage=wound.current_stage,
        initial_area_cm2=wound.initial_area_cm2,
        latest_area_cm2=latest_area,
        measurement_count=measurement_count,
        measurement_span_hours=measurement_span_hours,
        forecast_eligible=forecast_eligible,
        forecast_status=forecast_status,  # type: ignore[arg-type]
        predicted_healing_days=predicted_days,
        missing_sufficiency_items=missing_items,
        active_session_id=active_session.id if active_session else None,
        cumulative_lacs_release_pct=(
            round(active_session.cumulative_lacs_release_pct, 2) if active_session else 0.0
        ),
        latest_lacs_release_rate_pct=(
            latest_kinetics.lacs_release_rate_pct if latest_kinetics else None
        ),
        latest_zfms_pod_activity=(latest_kinetics.zfms_pod_activity if latest_kinetics else None),
        latest_zfms_sod_activity=(latest_kinetics.zfms_sod_activity if latest_kinetics else None),
        latest_risk_score=latest_kinetics.risk_score if latest_kinetics else None,
    )


async def readiness_for_wound_fast(
    db: DatabaseManager,
    wound_id: int,
    wound_type: str,
    settings: Settings,
) -> DemoAIReadiness:
    """Return the same readiness contract without loading chart/kinetic histories."""
    now = now_mysql_naive()
    async with db.sessionmaker() as session:
        wound = await session.get(Wound, wound_id)
        if wound is None:
            raise ValueError(f"Wound {wound_id} not found")
        policy = await _readiness_policy(session, wound_id)
        trend = await _trend_summary(session, wound_id, policy, now)
        healing = await _healing_summary(session, wound, policy, now)
    reconcile_forecast_eligibility(trend, healing)

    local_settings = settings.model_copy(
        update={"ai_api_key": None, "embedding_api_key": None, "rerank_api_key": None}
    )
    evidences: list[LiteratureEvidence]
    async with db.sessionmaker() as evidence_session:
        evidences = await retrieve_evidence(
            evidence_session,
            query=_READINESS_QUERY.get(wound_type, "创面 微环境 ZFMs LACS 愈合"),
            wound_type=wound_type,
            top_k=4,
            settings=local_settings,
            mode_override="BM25_ONLY",
        )
        if not evidences:
            evidences = await retrieve_evidence(
                evidence_session,
                query="创面 微环境 愈合 ZFMs LACS",
                wound_type=None,
                top_k=4,
                settings=local_settings,
                mode_override="BM25_ONLY",
            )
    readiness = evaluate_wound_readiness(trend, healing, evidences)
    return DemoAIReadiness.model_validate(readiness.as_ai_readiness())
