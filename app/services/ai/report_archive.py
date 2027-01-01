"""Formal AI report snapshot preparation, archival, persistence, listing, and deletion."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from weakref import WeakValueDictionary

import httpx
from pydantic import ValidationError
from sqlalchemy import delete, desc, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.models import AiMessage, AiReport, AiSession, Wound
from app.schemas.ai import AiReportResponse
from app.schemas.common import VerificationStatus
from app.services.ai.chart_builder import build_whitelisted_charts
from app.services.ai.draft_generator import LOCAL_ENGINE, build_local_clinical_draft
from app.services.ai.errors import (
    AiMessageArchiveUnavailableError,
    AiMessageNotFoundError,
    AiReportNotFoundError,
)
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import ALL_CLINICAL_TASKS, IntentPlan
from app.services.ai.repair_gate import VerifierFn, verification_with_engine
from app.services.ai.schemas import (
    PreparedReportSnapshot,
    ReportArchiveSnapshot,
    ReportRiskScoreMeta,
    VerificationResult,
)
from app.services.ai.session_store import annotate_citation_availability, load_json_object
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft

ChartBuilder = Callable[[ClinicalGroundTruth], list[dict[str, Any]]]
PipelineExecutor = Callable[..., Awaitable[Any]]

ARCHIVABLE_REPORT_STATUSES = frozenset(
    {VerificationStatus.PASSED, VerificationStatus.PARTIAL, VerificationStatus.CORRECTED}
)
RISK_SCORE_UNAVAILABLE_REASON = (
    "当前监测会话暂无符合数据来源与质控要求的有效动力学评估，感染风险暂不可用"
)

_ARCHIVE_WOUND_LOCKS: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

_FAST_REPORT_RAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "DIABETIC_FOOT": (
        "diabetic foot ulcer",
        "wound infection",
        "wound healing",
        "antimicrobial",
    ),
    "POST_OP_SSI": ("surgical site infection", "wound healing", "antimicrobial"),
    "PRESSURE_ULCER": ("pressure ulcer", "wound healing", "wound infection"),
    "DRUG_RESISTANT": (
        "wound infection",
        "MRSA",
        "antibacterial",
        "wound healing",
        "biomaterials",
    ),
}


@dataclass(slots=True)
class _ArchivedReportPayload:
    verification: dict[str, Any]
    status: VerificationStatus
    summary_md: str
    charts: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    model_used: str


def _archive_wound_lock(wound_id: int) -> asyncio.Lock:
    """Serialize fast-archive preparation per wound inside each SQLite/app process."""
    lock = _ARCHIVE_WOUND_LOCKS.get(wound_id)
    if lock is None:
        lock = asyncio.Lock()
        _ARCHIVE_WOUND_LOCKS[wound_id] = lock
    return lock


def build_report_archive_snapshot(healing: HealingAssessmentResult) -> ReportArchiveSnapshot:
    """Capture the same-run structured fields needed to archive a formal report."""
    risk_score = healing.latest_risk_score
    return ReportArchiveSnapshot(
        wound_stage=healing.current_stage,
        infection_risk_score=risk_score,
        predicted_healing_days=healing.predicted_healing_days,
        lacs_release_advice=healing.lacs_release_advice[:255],
        risk_score_meta=ReportRiskScoreMeta(
            model_version=healing.model_version if risk_score is not None else None,
            assessed_at=healing.latest_kinetics_assessed_at if risk_score is not None else None,
            session_id=healing.active_session_id,
            unavailable_reason=(None if risk_score is not None else RISK_SCORE_UNAVAILABLE_REASON),
        ),
    )


def build_prepared_formal_report(
    gt: ClinicalGroundTruth,
    *,
    verifier_fn: VerifierFn = verify_clinical_draft,
    chart_builder: ChartBuilder = build_whitelisted_charts,
) -> PreparedReportSnapshot:
    """Complete every formal-report task locally on the same evidence, then verify it."""
    report_intent = gt.intent.model_copy(
        update={
            "requested_tasks": list(ALL_CLINICAL_TASKS),
            "recommended_charts": ["microenv_trend", "lacs_kinetics", "area_healing"],
            "requires_forecast": True,
        }
    )
    formal_gt = gt.model_copy(update={"intent": report_intent})
    draft = build_local_clinical_draft("生成完整结构化 AI 临床诊断报告", formal_gt)
    verification = verifier_fn(draft, formal_gt)
    verification = verification_with_engine(
        verification, engine_used=LOCAL_ENGINE, fallback_reason=None
    )
    return PreparedReportSnapshot(
        summary_md=verification.verified_markdown,
        verification=verification,
        charts=chart_builder(formal_gt),
        citations=[ev.model_dump(mode="json") for ev in formal_gt.evidences],
        model_used=LOCAL_ENGINE,
    )


def archive_snapshot_for_turn(
    gt: ClinicalGroundTruth,
    verification: VerificationResult,
    *,
    verifier_fn: VerifierFn = verify_clinical_draft,
    chart_builder: ChartBuilder = build_whitelisted_charts,
) -> ReportArchiveSnapshot | None:
    """Prepare a verified formal report snapshot for every eligible doctor answer."""
    if gt.role != UserRole.DOCTOR or verification.status not in ARCHIVABLE_REPORT_STATUSES:
        return None
    if not verification.verified_markdown.strip():
        return None
    snapshot = build_report_archive_snapshot(gt.healing)
    if set(ALL_CLINICAL_TASKS).issubset(gt.intent.requested_tasks):
        return snapshot
    prepared = build_prepared_formal_report(
        gt,
        verifier_fn=verifier_fn,
        chart_builder=chart_builder,
    )
    if (
        prepared.verification.status not in ARCHIVABLE_REPORT_STATUSES
        or not prepared.summary_md.strip()
    ):
        return None
    return snapshot.model_copy(update={"version": 2, "prepared_report": prepared})


def local_formal_report_intent(wound_type: str) -> IntentPlan:
    """Deterministic complete-report intent with ASCII keywords to skip routing/translation LLMs."""
    return IntentPlan(
        time_window_hours=48,
        run_trend=True,
        run_healing=True,
        run_rag=True,
        rag_keywords=list(
            _FAST_REPORT_RAG_KEYWORDS.get(
                wound_type, ("wound healing", "wound infection", "antimicrobial")
            )
        ),
        recommended_charts=["microenv_trend", "lacs_kinetics", "area_healing"],
        question_focus="general",
        requires_forecast=True,
        requested_tasks=list(ALL_CLINICAL_TASKS),
    )


def _report_response_from_row(
    report: AiReport,
    *,
    verification: VerificationResult | dict[str, Any],
    charts: list[dict[str, Any]],
    citations: list[Any],
    risk_meta: ReportRiskScoreMeta,
) -> AiReportResponse:
    return AiReportResponse(
        id=report.id,
        wound_id=report.wound_id,
        session_id=report.session_id,
        wound_stage=report.wound_stage,
        infection_risk_score=report.infection_risk_score,
        risk_score_model_version=risk_meta.model_version,
        risk_score_assessed_at=risk_meta.assessed_at,
        risk_score_unavailable_reason=risk_meta.unavailable_reason,
        predicted_healing_days=report.predicted_healing_days,
        lacs_release_advice=report.lacs_release_advice,
        verification_status=VerificationStatus(report.verification_status),
        summary_md=report.summary_md,
        charts=charts,
        verification=verification,
        citations=citations,
        model_used=report.model_used,
        created_at=report.created_at,
    )


def _extract_risk_score_meta(
    ver_payload: dict[str, Any],
) -> tuple[str | None, datetime | None, str | None]:
    """Parse optional `risk_score_meta` embedded inside `verification_json`."""
    raw_meta = ver_payload.get("risk_score_meta")
    if not isinstance(raw_meta, dict):
        return None, None, None

    model_ver_raw = raw_meta.get("model_version")
    model_version = str(model_ver_raw) if isinstance(model_ver_raw, str) and model_ver_raw else None

    assessed_at: datetime | None = None
    assessed_raw = raw_meta.get("assessed_at")
    if isinstance(assessed_raw, datetime):
        assessed_at = assessed_raw
    elif isinstance(assessed_raw, str) and assessed_raw:
        try:
            assessed_at = datetime.fromisoformat(assessed_raw)
        except ValueError:
            assessed_at = None

    reason_raw = raw_meta.get("unavailable_reason")
    unavailable_reason = str(reason_raw) if isinstance(reason_raw, str) and reason_raw else None
    return model_version, assessed_at, unavailable_reason


async def _find_existing_report_for_message(
    session: AsyncSession,
    *,
    wound_id: int,
    source_ai_message_id: int,
) -> AiReportResponse | None:
    """Acquire wound row lock and return an existing report archived from `source_ai_message_id`."""
    await session.scalar(select(Wound.id).where(Wound.id == wound_id).with_for_update())
    existing_reports = list(
        (
            await session.scalars(
                select(AiReport)
                .where(AiReport.wound_id == wound_id)
                .order_by(AiReport.id.asc())
                .with_for_update()
            )
        ).all()
    )
    for existing in existing_reports:
        if (
            load_json_object(existing.verification_json).get("source_ai_message_id")
            == source_ai_message_id
        ):
            await session.commit()
            reports = await list_wound_reports(session, wound_id)
            match = next((row for row in reports if row.id == existing.id), None)
            if match is not None:
                return match
            raise AiMessageArchiveUnavailableError("AI message archive snapshot is unavailable")
    return None


async def _load_archivable_message(
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    message_id: int,
) -> tuple[AiMessage, int, VerificationStatus]:
    """Validate doctor ownership and archival eligibility of a verified assistant message."""
    message_row = (
        await session.execute(
            select(AiMessage, AiSession.id)
            .join(AiSession, AiSession.id == AiMessage.ai_session_id)
            .where(
                AiMessage.id == message_id,
                AiMessage.role == "assistant",
                AiSession.user_id == doctor.user_id,
                AiSession.wound_id == wound.id,
            )
        )
    ).first()
    if message_row is None:
        raise AiMessageNotFoundError("Verified AI message not found")
    message, ai_session_id = message_row
    try:
        verified_status = VerificationStatus(message.verification_status)
    except ValueError:
        raise AiMessageArchiveUnavailableError("AI message is not eligible for archival") from None
    if verified_status not in ARCHIVABLE_REPORT_STATUSES or not message.content.strip():
        raise AiMessageArchiveUnavailableError("AI message is not eligible for archival")
    return message, ai_session_id, verified_status


def _parse_archive_snapshot(verification_payload: dict[str, Any]) -> ReportArchiveSnapshot | None:
    """Pop and validate the internal `report_archive` snapshot from `verification_payload`."""
    snapshot_raw = verification_payload.pop("report_archive", None)
    if not isinstance(snapshot_raw, dict):
        return None
    try:
        return ReportArchiveSnapshot.model_validate(snapshot_raw)
    except (ValidationError, TypeError, ValueError):
        return None


def _resolve_archived_payload(
    message: AiMessage,
    snapshot: ReportArchiveSnapshot,
    verification_payload: dict[str, Any],
    verified_status: VerificationStatus,
) -> _ArchivedReportPayload | None:
    """Extract report fields from a prepared snapshot or an already-complete assistant turn."""
    if snapshot.prepared_report is not None:
        prepared = snapshot.prepared_report
        if (
            prepared.verification.status not in ARCHIVABLE_REPORT_STATUSES
            or not prepared.summary_md.strip()
        ):
            return None
        return _ArchivedReportPayload(
            verification=prepared.verification.model_dump(mode="json"),
            status=prepared.verification.status,
            summary_md=prepared.summary_md,
            charts=prepared.charts,
            citations=prepared.citations,
            model_used=prepared.model_used,
        )

    try:
        charts = json.loads(message.charts_json or "[]")
        citations = json.loads(message.citations_json or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(charts, list) or not isinstance(citations, list):
        return None
    return _ArchivedReportPayload(
        verification=verification_payload,
        status=verified_status,
        summary_md=message.content,
        charts=charts,
        citations=citations,
        model_used=message.model_used,
    )


async def generate_and_persist_report(
    db: DatabaseManager,
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    settings: Settings,
    pipeline_executor: PipelineExecutor,
    transport: httpx.AsyncBaseTransport | None = None,
    fast_local: bool = False,
    source_ai_message_id: int | None = None,
) -> AiReportResponse:
    """Run the Verify-Before-Emit pipeline and persist a structured `t_ai_report` (DOCTOR only)."""
    report_question = (
        f"请生成创面 {wound.wound_code}（{wound.wound_site}）的综合微环境评估、"
        "4% LACS/ZFMs 动力学分析与愈合随访报告。"
    )
    if fast_local:
        bundle = await pipeline_executor(
            db,
            wound=wound,
            question=report_question,
            current_user=doctor,
            settings=settings,
            transport=transport,
            intent_override=local_formal_report_intent(wound.wound_type),
            force_local_draft=True,
            rag_mode_override="BM25_ONLY",
        )
    else:
        bundle = await pipeline_executor(
            db,
            wound=wound,
            question=report_question,
            current_user=doctor,
            settings=settings,
            transport=transport,
        )
    if fast_local and (
        bundle.verification.status not in ARCHIVABLE_REPORT_STATUSES
        or not bundle.verification.verified_markdown.strip()
    ):
        raise AiMessageArchiveUnavailableError("AI message archive snapshot is unavailable")

    snapshot = build_report_archive_snapshot(bundle.ground_truth.healing)
    risk_meta = snapshot.risk_score_meta
    ver_dict = bundle.verification.model_dump(mode="json")
    ver_dict["risk_score_meta"] = risk_meta.model_dump(mode="json")
    if source_ai_message_id is not None:
        ver_dict["source_ai_message_id"] = source_ai_message_id
        # MySQL multi-worker safety: recheck under the wound row lock before inserting.
        existing_match = await _find_existing_report_for_message(
            session,
            wound_id=wound.id,
            source_ai_message_id=source_ai_message_id,
        )
        if existing_match is not None:
            return existing_match

    cites_list = [ev.model_dump(mode="json") for ev in bundle.citations]
    report = AiReport(
        wound_id=wound.id,
        session_id=risk_meta.session_id,
        wound_stage=snapshot.wound_stage,
        infection_risk_score=snapshot.infection_risk_score,
        predicted_healing_days=snapshot.predicted_healing_days,
        lacs_release_advice=snapshot.lacs_release_advice,
        verification_status=bundle.verification.status.value,
        summary_md=bundle.verification.verified_markdown,
        charts_json=json.dumps(bundle.charts, ensure_ascii=False),
        verification_json=json.dumps(ver_dict, ensure_ascii=False),
        citations_json=json.dumps(cites_list, ensure_ascii=False),
        model_used=bundle.model_used,
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)

    return _report_response_from_row(
        report,
        verification=ver_dict,
        charts=bundle.charts,
        citations=bundle.citations,
        risk_meta=risk_meta,
    )


async def archive_verified_chat_message(
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    message_id: int,
) -> AiReportResponse | None:
    """Archive a prepared verified report, or return None so eligible legacy data is regenerated."""
    message, ai_session_id, verified_status = await _load_archivable_message(
        session,
        wound=wound,
        doctor=doctor,
        message_id=message_id,
    )

    # Serialize archive retries per wound so one source message maps to exactly one report.
    existing_match = await _find_existing_report_for_message(
        session,
        wound_id=wound.id,
        source_ai_message_id=message.id,
    )
    if existing_match is not None:
        return existing_match

    verification_payload = load_json_object(message.verification_json)
    snapshot = _parse_archive_snapshot(verification_payload)
    if snapshot is None:
        # Commit the lock before the route performs local deterministic regeneration.
        await session.commit()
        return None

    archived_payload = _resolve_archived_payload(
        message,
        snapshot,
        verification_payload,
        verified_status,
    )
    if archived_payload is None:
        await session.commit()
        return None

    report_verification = archived_payload.verification
    report_verification["risk_score_meta"] = snapshot.risk_score_meta.model_dump(mode="json")
    report_verification["source_ai_message_id"] = message.id
    report_verification["source_ai_session_id"] = ai_session_id
    report = AiReport(
        wound_id=wound.id,
        session_id=snapshot.risk_score_meta.session_id,
        wound_stage=snapshot.wound_stage,
        infection_risk_score=snapshot.infection_risk_score,
        predicted_healing_days=snapshot.predicted_healing_days,
        lacs_release_advice=snapshot.lacs_release_advice,
        verification_status=archived_payload.status.value,
        summary_md=archived_payload.summary_md,
        charts_json=json.dumps(archived_payload.charts, ensure_ascii=False),
        verification_json=json.dumps(report_verification, ensure_ascii=False),
        citations_json=json.dumps(archived_payload.citations, ensure_ascii=False),
        model_used=archived_payload.model_used,
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)
    return _report_response_from_row(
        report,
        verification=report_verification,
        charts=archived_payload.charts,
        citations=archived_payload.citations,
        risk_meta=snapshot.risk_score_meta,
    )


async def archive_report_for_message(
    db: DatabaseManager,
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    settings: Settings,
    message_id: int,
    pipeline_executor: PipelineExecutor,
) -> AiReportResponse:
    """Serialize archive per wound, reusing prepared reports or locally regenerating legacy ones."""
    async with _archive_wound_lock(wound.id):
        archived = await archive_verified_chat_message(
            session,
            wound=wound,
            doctor=doctor,
            message_id=message_id,
        )
        if archived is not None:
            return archived
        return await generate_and_persist_report(
            db,
            session,
            wound=wound,
            doctor=doctor,
            settings=settings,
            pipeline_executor=pipeline_executor,
            fast_local=True,
            source_ai_message_id=message_id,
        )


async def delete_wound_ai_report(
    session: AsyncSession,
    *,
    wound_id: int,
    report_id: int,
) -> None:
    """Permanently delete one archived report inside the specified wound; keep source chats."""
    try:
        result = await session.execute(
            delete(AiReport)
            .where(AiReport.id == report_id, AiReport.wound_id == wound_id)
            .execution_options(synchronize_session=False)
        )
        if not isinstance(result, CursorResult) or result.rowcount != 1:
            raise AiReportNotFoundError("AI report not found")
        await session.commit()
    except Exception:
        await session.rollback()
        raise


async def list_wound_reports(
    session: AsyncSession,
    wound_id: int,
) -> list[AiReportResponse]:
    """List persisted verified AI reports for an authorized wound."""
    rows = list(
        (
            await session.scalars(
                select(AiReport)
                .where(AiReport.wound_id == wound_id)
                .order_by(desc(AiReport.created_at), desc(AiReport.id))
            )
        ).all()
    )
    results: list[AiReportResponse] = []
    for r in rows:
        ver_payload: dict[str, Any] = json.loads(r.verification_json) if r.verification_json else {}
        model_version, assessed_at, unavailable_reason = _extract_risk_score_meta(ver_payload)
        if r.infection_risk_score is None and unavailable_reason is None:
            unavailable_reason = RISK_SCORE_UNAVAILABLE_REASON
        results.append(
            AiReportResponse(
                id=r.id,
                wound_id=r.wound_id,
                session_id=r.session_id,
                wound_stage=r.wound_stage,
                infection_risk_score=r.infection_risk_score,
                risk_score_model_version=model_version,
                risk_score_assessed_at=assessed_at,
                risk_score_unavailable_reason=unavailable_reason,
                predicted_healing_days=r.predicted_healing_days,
                lacs_release_advice=r.lacs_release_advice,
                verification_status=VerificationStatus(r.verification_status),
                summary_md=r.summary_md,
                charts=json.loads(r.charts_json) if r.charts_json else [],
                verification=ver_payload,
                citations=json.loads(r.citations_json) if r.citations_json else [],
                model_used=r.model_used,
                created_at=r.created_at,
            )
        )
    await annotate_citation_availability(session, [row.citations for row in results])
    return results
