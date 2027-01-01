"""Verify-Before-Emit AI Clinical Decision Pipeline Orchestrator (3-way parallel + SSE)."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.logging import get_logger
from app.core.security import TokenPayload
from app.models import Wound
from app.schemas.ai import AiReportResponse
from app.services.ai.chart_builder import build_whitelisted_charts
from app.services.ai.draft_generator import (
    LOCAL_ENGINE,
    build_local_clinical_draft,
    select_aligned_citation_ids,
    synthesize_draft_via_llm,
)
from app.services.ai.errors import (
    AiMessageArchiveUnavailableError,
    AiMessageNotFoundError,
    AiReportNotFoundError,
    AiSessionNotFoundError,
    AiSessionWoundMismatchError,
)
from app.services.ai.evidence_aggregator import (
    build_clinical_ground_truth,
    gather_three_way_evidence,
)
from app.services.ai.healing_service import HealingAssessmentResult, analyze_wound_healing
from app.services.ai.intent_router import IntentPlan, route_intent
from app.services.ai.repair_gate import (
    verification_step_status,
    verify_with_bounded_repair,
)
from app.services.ai.report_archive import (
    RISK_SCORE_UNAVAILABLE_REASON,
    archive_verified_chat_message,
    delete_wound_ai_report,
    list_wound_reports,
)
from app.services.ai.report_archive import (
    archive_report_for_message as _archive_report_for_message_impl,
)
from app.services.ai.report_archive import (
    archive_snapshot_for_turn as _archive_snapshot_for_turn_impl,
)
from app.services.ai.report_archive import (
    generate_and_persist_report as _generate_and_persist_report_impl,
)
from app.services.ai.schemas import (
    ReportArchiveSnapshot,
    StructuredClinicalDraft,
    VerificationResult,
)
from app.services.ai.session_store import (
    delete_user_ai_session,
    list_user_ai_sessions,
    persist_chat_turn,
    validate_ai_session_binding,
)
from app.services.ai.trend_service import TrendAnalysisResult, analyze_wound_trends
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft
from app.services.data_provenance import SourcePolicy
from app.services.rag import retrieve_evidence
from app.services.rag.schemas import LiteratureEvidence

logger = get_logger(__name__)

# Backward-compatible internal aliases used by existing unit tests and callers.
_select_aligned_citation_ids = select_aligned_citation_ids
_build_local_clinical_draft = build_local_clinical_draft
_synthesize_draft_via_llm = synthesize_draft_via_llm
_persist_chat_turn = persist_chat_turn

_STAGE_LABELS: dict[str, tuple[str, str]] = {
    "intent": ("意图理解", "Intent Router 结构化路由"),
    "parallel_evidence": ("三路证据分析", "趋势分析 / 愈合预测 / 独立 RAG 并行"),
    "aggregate": ("证据汇总", "生成不可篡改 GroundTruth JSON"),
    "draft": ("结构化草稿", "服务端缓冲，绝不裸推未校验正文"),
    "verify": ("五层一致性校验", "数值·引用·证据·充分性·红线"),
    "emit": ("裁决并输出", "Verify-Before-Emit 门禁放行"),
}

_STREAM_ERRORS = {
    "session_mismatch": "AI 对话会话与当前用户或创面不匹配，未保存本次内容。",
    "evidence_error": "监测资料或文献查询失败，请稍后重试。",
    "chart_error": "分析图表生成失败，请重试。",
    "verification_error": "分析内容未能完成核验，请重试。",
    "persistence_error": "本次分析未能保存，请稍后重试。",
    "pipeline_error": "分析请求中断，请重试。",
}


@dataclass(slots=True)
class PipelineExecutionBundle:
    """Complete verified pipeline output used by both SSE streaming and persisted reports."""

    ground_truth: ClinicalGroundTruth
    verification: VerificationResult
    charts: list[dict[str, Any]]
    citations: list[LiteratureEvidence]
    pipeline_trace: list[dict[str, Any]]
    model_used: str
    repair_retry_count: int
    total_duration_ms: int


def _format_sse(event: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def _gather_three_way_evidence(
    db: DatabaseManager,
    *,
    wound: Wound,
    intent: IntentPlan,
    settings: Settings,
    source_policy: SourcePolicy = "auto",
    transport: httpx.AsyncBaseTransport | None = None,
    rag_mode_override: str | None = None,
) -> tuple[TrendAnalysisResult, HealingAssessmentResult, list[LiteratureEvidence]]:
    """Delegate to the shared 3-way evidence aggregator with module-level test hooks."""
    return await gather_three_way_evidence(
        db,
        wound=wound,
        intent=intent,
        settings=settings,
        source_policy=source_policy,
        transport=transport,
        rag_mode_override=rag_mode_override,
        trend_analyzer=analyze_wound_trends,
        healing_analyzer=analyze_wound_healing,
        evidence_retriever=retrieve_evidence,
    )


async def _verify_with_bounded_repair(
    *,
    question: str,
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
    settings: Settings,
    model_used: str,
    fallback_reason: str | None,
    transport: httpx.AsyncBaseTransport | None = None,
    simulate_internal_error: bool = False,
) -> tuple[VerificationResult, str, int]:
    """Delegate to the shared bounded-repair gate with module-level test hooks."""
    return await verify_with_bounded_repair(
        question=question,
        draft=draft,
        gt=gt,
        settings=settings,
        model_used=model_used,
        fallback_reason=fallback_reason,
        transport=transport,
        simulate_internal_error=simulate_internal_error,
        verifier_fn=verify_clinical_draft,
        draft_synthesizer=_synthesize_draft_via_llm,
    )


def _archive_snapshot_for_turn(
    gt: ClinicalGroundTruth,
    verification: VerificationResult,
) -> ReportArchiveSnapshot | None:
    """Delegate formal snapshot preparation with module-level verifier/chart hooks."""
    return _archive_snapshot_for_turn_impl(
        gt,
        verification,
        verifier_fn=verify_clinical_draft,
        chart_builder=build_whitelisted_charts,
    )


async def execute_verified_pipeline(
    db: DatabaseManager,
    *,
    wound: Wound,
    question: str,
    current_user: TokenPayload,
    settings: Settings,
    explicit_hours: int | None = None,
    source_policy: SourcePolicy = "auto",
    transport: httpx.AsyncBaseTransport | None = None,
    simulate_verifier_error: bool = False,
    intent_override: IntentPlan | None = None,
    force_local_draft: bool = False,
    rag_mode_override: str | None = None,
) -> PipelineExecutionBundle:
    """Execute the full Verify-Before-Emit pipeline and return the verified bundle."""
    started = time.perf_counter()
    trace: list[dict[str, Any]] = []

    def _record_step(key: str, status_str: str, dur_ms: int) -> None:
        label, sublabel = _STAGE_LABELS[key]
        trace.append(
            {
                "key": key,
                "label": label,
                "sublabel": sublabel,
                "status": status_str,
                "duration_ms": dur_ms,
            }
        )

    # Node 1: Intent Router
    t0 = time.perf_counter()
    intent = intent_override or await route_intent(
        question=question,
        wound_type=wound.wound_type,
        role=current_user.role,
        settings=settings,
        explicit_hours=explicit_hours,
        transport=transport,
    )
    _record_step("intent", "done", max(1, int((time.perf_counter() - t0) * 1000)))

    # Node 2-3: 3-Way Parallel Evidence Gathering
    t1 = time.perf_counter()
    trend_res, healing_res, evidences = await _gather_three_way_evidence(
        db,
        wound=wound,
        intent=intent,
        settings=settings,
        source_policy=source_policy,
        transport=transport,
        rag_mode_override=rag_mode_override,
    )
    _record_step("parallel_evidence", "done", max(1, int((time.perf_counter() - t1) * 1000)))

    # Node 4: GroundTruth Aggregator
    t2 = time.perf_counter()
    gt = build_clinical_ground_truth(
        wound=wound,
        role=current_user.role,
        intent=intent,
        trend=trend_res,
        healing=healing_res,
        evidences=evidences,
    )
    _record_step("aggregate", "done", max(1, int((time.perf_counter() - t2) * 1000)))

    # Node 5: Buffered StructuredClinicalDraft Synthesis
    t3 = time.perf_counter()
    diagnostics: dict[str, str] = {}
    if force_local_draft:
        draft = _build_local_clinical_draft(question, gt)
        model_used = LOCAL_ENGINE
        fallback_reason = None
    else:
        draft, model_used = await _synthesize_draft_via_llm(
            question, gt, settings, transport=transport, diagnostics=diagnostics
        )
        fallback_reason = diagnostics.get("fallback_reason")
    _record_step("draft", "done", max(1, int((time.perf_counter() - t3) * 1000)))

    # Node 6: 5-Layer Verifier + failure-aware, bounded repair policy
    t4 = time.perf_counter()
    verification, model_used, repair_retries = await _verify_with_bounded_repair(
        question=question,
        gt=gt,
        draft=draft,
        settings=settings,
        model_used=model_used,
        fallback_reason=fallback_reason,
        transport=transport,
        simulate_internal_error=simulate_verifier_error,
    )
    _record_step(
        "verify",
        verification_step_status(verification),
        max(1, int((time.perf_counter() - t4) * 1000)),
    )

    charts = build_whitelisted_charts(gt)
    total_ms = max(1, int((time.perf_counter() - started) * 1000))
    _record_step("emit", "done", 1)

    return PipelineExecutionBundle(
        ground_truth=gt,
        verification=verification,
        charts=charts,
        citations=evidences,
        pipeline_trace=trace,
        model_used=model_used,
        repair_retry_count=repair_retries,
        total_duration_ms=total_ms,
    )


async def _check_stream_session_binding(
    db: DatabaseManager,
    *,
    ai_session_id: int | None,
    user_id: int,
    wound_id: int,
) -> str | None:
    """Re-verify session ownership on stream entry, returning an SSE error frame if invalid."""
    if ai_session_id is None:
        return None
    try:
        async with db.sessionmaker() as check_session:
            await validate_ai_session_binding(
                check_session,
                ai_session_id=ai_session_id,
                user_id=user_id,
                wound_id=wound_id,
            )
    except (AiSessionNotFoundError, AiSessionWoundMismatchError):
        return _format_sse(
            "error",
            {
                "code": "session_mismatch",
                "stage": "intent",
                "message": _STREAM_ERRORS["session_mismatch"],
                "persisted": False,
                "terminal": True,
            },
        )
    return None


def _emit_verified_sse_payloads(
    verification: VerificationResult,
    *,
    repair_retry_count: int,
    chart_event: str,
    citation_event: str,
) -> list[str]:
    """Build Verify-Before-Emit frames: verification -> verified_chunk -> charts -> citations."""
    ver_payload = verification.model_dump(mode="json")
    ver_payload["repair_retry_count"] = repair_retry_count
    frames = [_format_sse("verification", ver_payload)]

    full_md = verification.verified_markdown
    chunk_size = 120
    for idx in range(0, max(1, len(full_md)), chunk_size):
        piece = full_md[idx : idx + chunk_size]
        frames.append(
            _format_sse(
                "verified_chunk",
                {
                    "delta": piece,
                    "accumulated": full_md[: idx + chunk_size],
                },
            )
        )

    frames.append(chart_event)
    frames.append(citation_event)
    return frames


async def _cancel_pending_stream_tasks(pending_tasks: set[asyncio.Task[Any]]) -> None:
    """Cancel and drain any unfinished background tasks when an SSE stream exits."""
    for task in pending_tasks:
        if not task.done():
            task.cancel()
    if pending_tasks:
        await asyncio.gather(*pending_tasks, return_exceptions=True)


async def stream_verified_chat_sse(
    db: DatabaseManager,
    *,
    wound: Wound,
    question: str,
    current_user: TokenPayload,
    settings: Settings,
    ai_session_id: int | None = None,
    explicit_hours: int | None = None,
    source_policy: SourcePolicy = "auto",
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[str]:
    """Verify-Before-Emit SSE stream enforcing strict order:

    `stage` -> `verification` -> `verified_chunk` -> `charts` -> `citations` -> `done`.
    """
    # Stream-entry re-check: the route already validated before returning a StreamingResponse,
    # but direct callers and concurrent state changes must not bypass the triple ownership guard.
    session_error = await _check_stream_session_binding(
        db,
        ai_session_id=ai_session_id,
        user_id=current_user.user_id,
        wound_id=wound.id,
    )
    if session_error is not None:
        yield session_error
        return

    started = time.perf_counter()
    steps: list[dict[str, Any]] = [
        {"key": k, "label": lbl, "sublabel": sub, "status": "pending"}
        for k, (lbl, sub) in _STAGE_LABELS.items()
    ]

    active_stage_idx = 0
    pending_tasks: set[asyncio.Task[Any]] = set()

    async def _heartbeats(task: asyncio.Task[Any]) -> AsyncIterator[str]:
        pending_tasks.add(task)
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=3.0)
            if not done:
                yield ": keepalive\n\n"

    def _step_event(idx: int, status_str: str, duration_ms: int | None = None) -> str:
        nonlocal active_stage_idx
        active_stage_idx = idx
        steps[idx] = {**steps[idx], "status": status_str}
        if duration_ms is not None:
            steps[idx]["duration_ms"] = duration_ms
        return _format_sse("stage", {"steps": list(steps), "active_stage": steps[idx]["key"]})

    code = "pipeline_error"
    try:
        # Stage 0: Intent (with SSE keepalive heartbeats to prevent proxy/NAT idle drops)
        yield _step_event(0, "running")
        t0 = time.perf_counter()
        intent_task = asyncio.create_task(
            route_intent(
                question=question,
                wound_type=wound.wound_type,
                role=current_user.role,
                settings=settings,
                explicit_hours=explicit_hours,
                transport=transport,
            )
        )
        async for heartbeat in _heartbeats(intent_task):
            yield heartbeat
        intent = intent_task.result()
        yield _step_event(0, "done", max(1, int((time.perf_counter() - t0) * 1000)))

        # Stage 1: 3-Way Parallel Evidence
        yield _step_event(1, "running")
        t1 = time.perf_counter()
        code = "evidence_error"
        evidence_task = asyncio.create_task(
            _gather_three_way_evidence(
                db,
                wound=wound,
                intent=intent,
                settings=settings,
                source_policy=source_policy,
                transport=transport,
            )
        )
        async for heartbeat in _heartbeats(evidence_task):
            yield heartbeat
        trend_res, healing_res, evidences = evidence_task.result()
        code = "pipeline_error"
        yield _step_event(1, "done", max(1, int((time.perf_counter() - t1) * 1000)))

        # Stage 2: Aggregate GroundTruth
        yield _step_event(2, "running")
        t2 = time.perf_counter()
        gt = build_clinical_ground_truth(
            wound=wound,
            role=current_user.role,
            intent=intent,
            trend=trend_res,
            healing=healing_res,
            evidences=evidences,
        )
        yield _step_event(2, "done", max(1, int((time.perf_counter() - t2) * 1000)))

        # Stage 3: Buffered StructuredClinicalDraft (NEVER streamed before verification!)
        yield _step_event(3, "running")
        t3 = time.perf_counter()
        code = "verification_error"
        draft_diagnostics: dict[str, str] = {}
        draft_task = asyncio.create_task(
            _synthesize_draft_via_llm(
                question, gt, settings, transport=transport, diagnostics=draft_diagnostics
            )
        )
        async for heartbeat in _heartbeats(draft_task):
            yield heartbeat
        draft, model_used = draft_task.result()
        fallback_reason = draft_diagnostics.get("fallback_reason")
        yield _step_event(3, "done", max(1, int((time.perf_counter() - t3) * 1000)))

        # Stage 4: 5-Layer Deterministic Verification + failure-aware, bounded repair
        yield _step_event(4, "running")
        t4 = time.perf_counter()
        code = "verification_error"
        verify_task = asyncio.create_task(
            _verify_with_bounded_repair(
                question=question,
                gt=gt,
                draft=draft,
                settings=settings,
                model_used=model_used,
                fallback_reason=fallback_reason,
                transport=transport,
            )
        )
        async for heartbeat in _heartbeats(verify_task):
            yield heartbeat
        verification, model_used, repair_retry_count = verify_task.result()
        yield _step_event(
            4,
            verification_step_status(verification),
            max(1, int((time.perf_counter() - t4) * 1000)),
        )

        active_stage_idx = 5
        code = "chart_error"
        charts = build_whitelisted_charts(gt)
        chart_event = _format_sse("charts", {"charts": charts})
        code = "pipeline_error"
        citations_payload = [ev.model_dump(mode="json") for ev in evidences]
        citation_event = _format_sse("citations", {"citations": citations_payload})

        # === STRICT VERIFY-BEFORE-EMIT ORDER ===
        for frame in _emit_verified_sse_payloads(
            verification,
            repair_retry_count=repair_retry_count,
            chart_event=chart_event,
            citation_event=citation_event,
        ):
            yield frame

        # Persist session & messages before emitting terminal `done`
        total_ms = max(1, int((time.perf_counter() - started) * 1000))
        steps[5] = {**steps[5], "status": "done", "duration_ms": max(1, total_ms // 10)}
        code = "persistence_error"
        try:
            archive_snapshot = _archive_snapshot_for_turn(gt, verification)
            session_id_out, assistant_msg_id = await _persist_chat_turn(
                db,
                user_id=current_user.user_id,
                wound_id=wound.id,
                ai_session_id=ai_session_id,
                question=question,
                verification=verification,
                pipeline_trace=steps,
                charts=charts,
                citations=citations_payload,
                model_used=model_used,
                archive_snapshot=archive_snapshot,
            )
        except (AiSessionNotFoundError, AiSessionWoundMismatchError):
            code = "session_mismatch"
            raise

        code = "pipeline_error"
        yield _format_sse(
            "done",
            {
                "ai_session_id": session_id_out,
                "message_id": assistant_msg_id,
                "verification_status": verification.status.value,
                "model_used": model_used,
                "total_duration_ms": total_ms,
            },
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        stage = steps[active_stage_idx]["key"]
        logger.error("ai_stream_failed", stage=stage, code=code, error_type=type(exc).__name__)
        yield _step_event(active_stage_idx, "error")
        yield _format_sse(
            "error",
            {
                "code": code,
                "stage": stage,
                "message": _STREAM_ERRORS[code],
                "persisted": False,
                "terminal": True,
            },
        )
    finally:
        await _cancel_pending_stream_tasks(pending_tasks)


async def generate_and_persist_report(
    db: DatabaseManager,
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
    fast_local: bool = False,
    source_ai_message_id: int | None = None,
) -> AiReportResponse:
    """Run the Verify-Before-Emit pipeline and persist a structured `t_ai_report` (DOCTOR only)."""
    return await _generate_and_persist_report_impl(
        db,
        session,
        wound=wound,
        doctor=doctor,
        settings=settings,
        pipeline_executor=execute_verified_pipeline,
        transport=transport,
        fast_local=fast_local,
        source_ai_message_id=source_ai_message_id,
    )


async def archive_report_for_message(
    db: DatabaseManager,
    session: AsyncSession,
    *,
    wound: Wound,
    doctor: TokenPayload,
    settings: Settings,
    message_id: int,
) -> AiReportResponse:
    """Serialize archive per wound, reusing prepared reports or locally regenerating legacy ones."""
    return await _archive_report_for_message_impl(
        db,
        session,
        wound=wound,
        doctor=doctor,
        settings=settings,
        message_id=message_id,
        pipeline_executor=execute_verified_pipeline,
    )


__all__ = [
    "LOCAL_ENGINE",
    "RISK_SCORE_UNAVAILABLE_REASON",
    "AiMessageArchiveUnavailableError",
    "AiMessageNotFoundError",
    "AiReportNotFoundError",
    "AiSessionNotFoundError",
    "AiSessionWoundMismatchError",
    "IntentPlan",
    "PipelineExecutionBundle",
    "archive_report_for_message",
    "archive_verified_chat_message",
    "delete_user_ai_session",
    "delete_wound_ai_report",
    "execute_verified_pipeline",
    "generate_and_persist_report",
    "list_user_ai_sessions",
    "list_wound_reports",
    "stream_verified_chat_sse",
    "validate_ai_session_binding",
]
