"""Shared 3-way parallel evidence gathering and GroundTruth aggregation."""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import UserRole
from app.models import MonitoringSession as MS
from app.models import Patient, SensorReading, Wound, WoundMeasurement
from app.services.ai.healing_service import HealingAssessmentResult, analyze_wound_healing
from app.services.ai.intent_router import IntentPlan
from app.services.ai.sufficiency import DEMO_INIT_NOTES_PREFIX
from app.services.ai.trend_service import TrendAnalysisResult, analyze_wound_trends
from app.services.ai.verifier import ClinicalGroundTruth
from app.services.data_provenance import REAL_TELEMETRY_SOURCES, SourcePolicy
from app.services.rag import retrieve_evidence
from app.services.rag.schemas import LiteratureEvidence

TrendAnalyzer = Callable[..., Awaitable[TrendAnalysisResult]]
HealingAnalyzer = Callable[..., Awaitable[HealingAssessmentResult]]
EvidenceRetriever = Callable[..., Awaitable[list[LiteratureEvidence]]]


async def _resolve_effective_source_policy(
    db: DatabaseManager,
    *,
    wound_id: int,
    source_policy: SourcePolicy,
) -> SourcePolicy:
    """Resolve `auto` to `demo_sim_only` only for isolated one-click simulated demo wounds."""
    if source_policy != "auto":
        return source_policy

    async with db.sessionmaker() as probe_session:
        patient_is_simulated = await probe_session.scalar(
            select(Patient.is_simulated)
            .join(Wound, Wound.patient_id == Patient.id)
            .where(Wound.id == wound_id)
        )
        if not patient_is_simulated:
            return source_policy

        has_real_telemetry = await probe_session.scalar(
            select(SensorReading.id)
            .join(MS, MS.id == SensorReading.session_id)
            .where(
                MS.wound_id == wound_id,
                SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
            )
            .limit(1)
        )
        has_initialized_followup = await probe_session.scalar(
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
    return source_policy


def _reconcile_recent_telemetry_sufficiency(
    trend_res: TrendAnalysisResult,
    healing_res: HealingAssessmentResult,
) -> None:
    """Reconcile recent 24h valid reading sufficiency into `HealingAssessmentResult`."""
    if trend_res.recent_24h_valid_count >= 3:
        return
    msg = (
        f"近 24 小时有效 (VALID) 遥测样本不足 3 条（当前仅 {trend_res.recent_24h_valid_count} 条）"
    )
    if msg not in healing_res.missing_sufficiency_items:
        healing_res.missing_sufficiency_items.append(msg)
    healing_res.forecast_eligible = False
    healing_res.forecast_status = "INSUFFICIENT_DATA"
    healing_res.predicted_healing_days = None
    healing_res.predicted_healing_range_days = None


async def gather_three_way_evidence(
    db: DatabaseManager,
    *,
    wound: Wound,
    intent: IntentPlan,
    settings: Settings,
    source_policy: SourcePolicy = "auto",
    transport: httpx.AsyncBaseTransport | None = None,
    rag_mode_override: str | None = None,
    trend_analyzer: TrendAnalyzer = analyze_wound_trends,
    healing_analyzer: HealingAnalyzer = analyze_wound_healing,
    evidence_retriever: EvidenceRetriever = retrieve_evidence,
) -> tuple[TrendAnalysisResult, HealingAssessmentResult, list[LiteratureEvidence]]:
    """Collect all three evidence branches and drain siblings on failure or cancellation."""
    effective_source_policy = await _resolve_effective_source_policy(
        db,
        wound_id=wound.id,
        source_policy=source_policy,
    )

    async def _branch_trend() -> TrendAnalysisResult:
        async with db.sessionmaker() as s:
            return await trend_analyzer(
                s,
                wound_id=wound.id,
                time_window_hours=intent.time_window_hours,
                source_policy=effective_source_policy,
            )

    async def _branch_healing() -> HealingAssessmentResult:
        async with db.sessionmaker() as s:
            return await healing_analyzer(
                s,
                wound_id=wound.id,
                source_policy=effective_source_policy,
            )

    async def _branch_rag() -> list[LiteratureEvidence]:
        async with db.sessionmaker() as s:
            rag_query = " ".join(intent.rag_keywords) or wound.wound_type
            return await evidence_retriever(
                s,
                query=rag_query,
                wound_type=wound.wound_type,
                top_k=4,
                settings=settings,
                mode_override=rag_mode_override,
                transport=transport,
            )

    trend_task = asyncio.create_task(_branch_trend())
    healing_task = asyncio.create_task(_branch_healing())
    rag_task = asyncio.create_task(_branch_rag())
    branches = (trend_task, healing_task, rag_task)
    try:
        # Wait without propagating cancellation into concurrent database operations.
        done, _ = await asyncio.wait(branches, return_when=asyncio.FIRST_EXCEPTION)
        for completed in done:
            completed.result()  # Propagate the failure before reading any unfinished result.
    finally:
        pending = [branch for branch in branches if not branch.done()]
        if pending and settings.db_backend == "sqlite":
            # In-memory SQLite shares one connection. Let short queries drain before
            # cancelling siblings so they do not invalidate the same connection twice.
            await asyncio.wait(pending, timeout=0.25)
        for branch in branches:
            if not branch.done():
                branch.cancel()
            await asyncio.gather(branch, return_exceptions=True)

    trend_res = trend_task.result()
    healing_res = healing_task.result()
    evidences = rag_task.result()
    _reconcile_recent_telemetry_sufficiency(trend_res, healing_res)
    return trend_res, healing_res, evidences


def build_clinical_ground_truth(
    *,
    wound: Wound,
    role: UserRole,
    intent: IntentPlan,
    trend: TrendAnalysisResult,
    healing: HealingAssessmentResult,
    evidences: list[LiteratureEvidence],
) -> ClinicalGroundTruth:
    """Assemble the immutable `ClinicalGroundTruth` bundle shared by report and SSE paths."""
    return ClinicalGroundTruth(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        role=role,
        intent=intent,
        trend=trend,
        healing=healing,
        evidences=evidences,
    )


__all__ = [
    "AsyncSession",
    "EvidenceRetriever",
    "HealingAnalyzer",
    "TrendAnalyzer",
    "build_clinical_ground_truth",
    "gather_three_way_evidence",
]
