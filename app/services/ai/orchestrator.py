"""Verify-Before-Emit AI Clinical Decision Pipeline Orchestrator (3-way parallel + SSE)."""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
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
from app.core.logging import get_logger
from app.core.metrics import METRIC_REGISTRY
from app.core.security import TokenPayload, UserRole
from app.models import (
    AiMessage,
    AiReport,
    AiSession,
    KnowledgeDoc,
    Patient,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models import MonitoringSession as MS
from app.models.base import now_mysql_naive
from app.schemas.ai import AiMessageResponse, AiReportResponse, AiSessionResponse
from app.schemas.common import VerificationStatus
from app.services.ai.chart_builder import build_whitelisted_charts
from app.services.ai.healing_service import HealingAssessmentResult, analyze_wound_healing
from app.services.ai.intent_router import ALL_CLINICAL_TASKS, IntentPlan, route_intent
from app.services.ai.schemas import (
    DraftClaim,
    MetricReference,
    PreparedReportSnapshot,
    ReportArchiveSnapshot,
    ReportRiskScoreMeta,
    StructuredClinicalDraft,
    VerificationResult,
)
from app.services.ai.sufficiency import DEMO_INIT_NOTES_PREFIX, legacy_requested_tasks
from app.services.ai.trend_service import TrendAnalysisResult, analyze_wound_trends
from app.services.ai.verifier import (
    ClinicalGroundTruth,
    render_verified_markdown_from_claims,
    topics_align,
    verify_clinical_draft,
)
from app.services.data_provenance import REAL_TELEMETRY_SOURCES, SourcePolicy
from app.services.rag import retrieve_evidence
from app.services.rag.schemas import LiteratureEvidence

logger = get_logger(__name__)


class AiSessionNotFoundError(LookupError):
    """Requested AI conversation does not exist for this user."""


class AiSessionWoundMismatchError(ValueError):
    """Requested AI conversation belongs to a different wound."""


class AiMessageNotFoundError(LookupError):
    """Requested verified assistant message is not owned by this doctor and wound."""


class AiMessageArchiveUnavailableError(ValueError):
    """Message is not an eligible, complete, snapshot-backed formal report."""


class AiReportNotFoundError(LookupError):
    """Archived AI report does not exist under the requested wound."""


_ARCHIVABLE_REPORT_STATUSES = frozenset(
    {VerificationStatus.PASSED, VerificationStatus.PARTIAL, VerificationStatus.CORRECTED}
)
_ARCHIVE_WOUND_LOCKS: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def _archive_wound_lock(wound_id: int) -> asyncio.Lock:
    """Serialize fast-archive preparation per wound inside each SQLite/app process."""
    lock = _ARCHIVE_WOUND_LOCKS.get(wound_id)
    if lock is None:
        lock = asyncio.Lock()
        _ARCHIVE_WOUND_LOCKS[wound_id] = lock
    return lock


async def validate_ai_session_binding(
    session: AsyncSession,
    *,
    ai_session_id: int,
    user_id: int,
    wound_id: int,
) -> AiSession:
    """Enforce the `(user_id, wound_id, ai_session_id)` triple ownership contract."""
    ai_sess = await session.scalar(
        select(AiSession).where(
            AiSession.id == ai_session_id,
            AiSession.user_id == user_id,
        )
    )
    if ai_sess is None:
        raise AiSessionNotFoundError("AI conversation session not found")
    if ai_sess.wound_id != wound_id:
        raise AiSessionWoundMismatchError("AI session does not belong to the specified wound")
    return ai_sess


_STAGE_LABELS: dict[str, tuple[str, str]] = {
    "intent": ("意图理解", "Intent Router 结构化路由"),
    "parallel_evidence": ("三路证据分析", "趋势分析 / 愈合预测 / 独立 RAG 并行"),
    "aggregate": ("证据汇总", "生成不可篡改 GroundTruth JSON"),
    "draft": ("结构化草稿", "服务端缓冲，绝不裸推未校验正文"),
    "verify": ("五层一致性校验", "数值·引用·证据·充分性·红线"),
    "emit": ("裁决并输出", "Verify-Before-Emit 门禁放行"),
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


def _select_aligned_citation_ids(
    statement: str,
    evidences: list[LiteratureEvidence],
    *,
    limit: int = 2,
) -> list[int]:
    """Select retrieved citation IDs that share topical overlap with `statement`."""
    selected: list[int] = []
    for ev in evidences:
        if ev.content_scope == "METADATA_ONLY":
            continue
        if len(selected) >= limit:
            break
        ev_text = (
            f"{ev.title} {ev.excerpt} {ev.parent_context} {' '.join(ev.supported_assertions)}"
        ).lower()
        if topics_align(statement, ev_text):
            selected.append(ev.citation_id)
    return selected


def _build_local_clinical_draft(
    question: str,
    gt: ClinicalGroundTruth,
) -> StructuredClinicalDraft:
    """Deterministic GroundTruth-grounded draft synthesis (zero-network offline fallback)."""
    window_str = f"{gt.intent.time_window_hours}h"
    claims: list[DraftClaim] = []
    requested = set(gt.intent.requested_tasks or legacy_requested_tasks(gt.intent))
    telemetry_requested = bool(requested & {"microenv_interpretation", "infection_trend"})
    kinetics_requested = bool(requested & {"lacs_release", "zfms_activity"})
    area_requested = bool(requested & {"area_change", "healing_forecast"})

    if gt.role == UserRole.PATIENT:
        if gt.trend.metrics:
            ph_stat = gt.trend.metrics.get("ph")
            temp_stat = gt.trend.metrics.get("temp")
            refs: list[MetricReference] = []
            snap_parts: list[str] = []
            if ph_stat is not None:
                refs.append(
                    MetricReference(
                        metric_key="ph",
                        value=ph_stat.latest,
                        unit=METRIC_REGISTRY["ph"].unit,
                        time_window=window_str,
                        stat_type="latest",
                        data_source=gt.trend.latest_data_source,
                    )
                )
                snap_parts.append(f"创面酸碱度 **pH {ph_stat.latest:.2f}**")
            if temp_stat is not None:
                refs.append(
                    MetricReference(
                        metric_key="temp",
                        value=temp_stat.latest,
                        unit=METRIC_REGISTRY["temp"].unit,
                        time_window=window_str,
                        stat_type="latest",
                        data_source=gt.trend.latest_data_source,
                    )
                )
                snap_parts.append(f"局部温度 **{temp_stat.latest:.2f} °C**")
            if snap_parts:
                stmt = (
                    f"近 {window_str} 本人授权监测快照（VALID {gt.trend.valid_count} 条）："
                    + "、".join(snap_parts)
                    + "。"
                )
                claims.append(
                    DraftClaim(
                        statement=stmt,
                        claim_type="OBSERVATION",
                        metric_refs=refs,
                        citation_ids=[],
                    )
                )

        if "洗澡" in question or "防水" in question:
            care_stmt = (
                "贴片最外层为医用级 Parylene 防水透湿封装，可应对日常轻微飞溅，"
                "但建议避免长时间浸泡或高压淋浴直冲边缘。"
            )
        elif "换药" in question:
            care_stmt = (
                "请严格遵循主管医护设定的复诊换药时间；"
                "贴片 72 小时仅为耗材参考使用上限，不可替代医嘱换药安排。"
            )
        else:
            care_stmt = (
                "请保持贴片周边皮肤干燥洁净，避免压迫牵拉创面，"
                "并在「护理记录」中记录主观疼痛或渗液变化供医护参考。"
            )
        if gt.healing.forecast_status == "ZERO_AREA_PENDING_CONFIRMATION":
            care_stmt += "最新测量面积为零，暂不推算剩余愈合天数，请由主管医护检查并确认愈合状态。"
        if not gt.evidences:
            care_stmt += "当前知识库未检索到直接相关文献依据。"
        patient_cites = _select_aligned_citation_ids(care_stmt, gt.evidences, limit=1)
        cite_suffix = "".join(f"[{cid}]" for cid in patient_cites)
        claims.append(
            DraftClaim(
                statement=f"{care_stmt[:-1]}{cite_suffix}。" if cite_suffix else care_stmt,
                claim_type="CARE_ADVICE",
                metric_refs=[],
                citation_ids=patient_cites,
            )
        )
        return StructuredClinicalDraft(
            claims=claims,
            summary_md=render_verified_markdown_from_claims(claims, gt),
        )

    # Clinician (DOCTOR) structured draft: every clinical figure bound to MetricReference
    if gt.trend.metrics and telemetry_requested:
        obs_refs: list[MetricReference] = []
        obs_parts: list[str] = []
        for key in ("ph", "ros", "glucose", "temp", "humidity", "conductivity"):
            stat = gt.trend.metrics.get(key)
            if stat is None:
                continue
            spec = METRIC_REGISTRY[key]
            obs_refs.append(
                MetricReference(
                    metric_key=key,
                    value=stat.latest,
                    unit=spec.unit,
                    time_window=window_str,
                    stat_type="latest",
                    data_source=gt.trend.latest_data_source,
                )
            )
            obs_refs.append(
                MetricReference(
                    metric_key=key,
                    value=stat.mean,
                    unit=spec.unit,
                    time_window=window_str,
                    stat_type="mean",
                    data_source=gt.trend.latest_data_source,
                )
            )
            dir_cn = {"rising": "上升", "falling": "下降", "stable": "平稳"}.get(
                stat.direction, "平稳"
            )
            obs_parts.append(
                f"{spec.label} **{stat.latest:.{spec.precision}f} {spec.unit}**"
                f"（均值 {stat.mean:.{spec.precision}f} {spec.unit}，趋势{dir_cn}）"
            )

        obs_stmt = (
            f"基于近 {window_str} 非 INVALID 实测数据（VALID {gt.trend.valid_count} 条，"
            f"SUSPECT {gt.trend.suspect_count} 条，"
            f"已隔离 INVALID {gt.trend.invalid_excluded_count} 条）：" + "；".join(obs_parts) + "。"
        )
        claims.append(
            DraftClaim(
                statement=obs_stmt,
                claim_type="OBSERVATION",
                metric_refs=obs_refs,
                citation_ids=[],
            )
        )

        if gt.trend.temporal_associations:
            recent_assocs = gt.trend.temporal_associations[-2:]
            assoc_refs: list[MetricReference] = []
            for assoc in recent_assocs:
                for dk, dv in assoc.metric_deltas.items():
                    dspec = METRIC_REGISTRY.get(dk)
                    if dspec is not None:
                        assoc_refs.append(
                            MetricReference(
                                metric_key=dk,
                                value=dv,
                                unit=dspec.unit,
                                time_window=window_str,
                                stat_type="delta",
                                data_source=gt.trend.latest_data_source,
                            )
                        )
            assoc_stmt = "；".join(a.association_note for a in recent_assocs) + "。"
            claims.append(
                DraftClaim(
                    statement=assoc_stmt,
                    claim_type="TREND",
                    metric_refs=assoc_refs,
                    citation_ids=[],
                )
            )

    # Branch 2a: LACS/ZFMs kinetics assessment (bound with model_version)
    if kinetics_requested and gt.healing.latest_lacs_release_rate_pct is not None:
        kin_refs: list[MetricReference] = [
            MetricReference(
                metric_key="lacs_release_rate_pct",
                value=gt.healing.latest_lacs_release_rate_pct,
                unit="%",
                time_window=window_str,
                stat_type="latest",
                data_source=gt.trend.latest_data_source,
                model_version=gt.healing.model_version,
            ),
            MetricReference(
                metric_key="cumulative_lacs_release_pct",
                value=gt.healing.cumulative_lacs_release_pct,
                unit="%",
                time_window=window_str,
                stat_type="value",
                data_source=gt.trend.latest_data_source,
                model_version=gt.healing.model_version,
            ),
        ]
        kin_parts: list[str] = [
            f"4% LACS 瞬时释药速率 **{gt.healing.latest_lacs_release_rate_pct:.1f}%**",
            f"本会话累计释药 **{gt.healing.cumulative_lacs_release_pct:.2f}%**",
        ]
        if gt.healing.latest_zfms_pod_activity is not None:
            kin_refs.append(
                MetricReference(
                    metric_key="zfms_pod_activity",
                    value=gt.healing.latest_zfms_pod_activity,
                    unit="%",
                    time_window=window_str,
                    stat_type="latest",
                    data_source=gt.trend.latest_data_source,
                    model_version=gt.healing.model_version,
                )
            )
            kin_parts.append(f"ZFMs POD 活性 **{gt.healing.latest_zfms_pod_activity:.1f}%**")
        if gt.healing.latest_zfms_sod_activity is not None:
            kin_refs.append(
                MetricReference(
                    metric_key="zfms_sod_activity",
                    value=gt.healing.latest_zfms_sod_activity,
                    unit="%",
                    time_window=window_str,
                    stat_type="latest",
                    data_source=gt.trend.latest_data_source,
                    model_version=gt.healing.model_version,
                )
            )
            kin_parts.append(f"ZFMs SOD 活性 **{gt.healing.latest_zfms_sod_activity:.1f}%**")
        if gt.healing.latest_risk_score is not None:
            kin_refs.append(
                MetricReference(
                    metric_key="risk_score",
                    value=float(gt.healing.latest_risk_score),
                    unit="分",
                    time_window=window_str,
                    stat_type="latest",
                    data_source=gt.trend.latest_data_source,
                    model_version=gt.healing.model_version,
                )
            )
            kin_parts.append(f"综合感染风险评分 **{gt.healing.latest_risk_score} 分**")
        kin_stmt = (
            f"贴片动力学推演（模型 `{gt.healing.model_version}`）："
            + "，".join(kin_parts)
            + "；建议结合微环境变化持续复核敷料响应状态。"
        )
        claims.append(
            DraftClaim(
                statement=kin_stmt,
                claim_type="FORECAST",
                metric_refs=kin_refs,
                citation_ids=[],
            )
        )
    elif kinetics_requested:
        claims.append(
            DraftClaim(
                statement=(
                    "当前监测会话暂无有效动力学推演记录，感染风险评估暂不可用，"
                    "建议待有效遥测接入后复核 4% LACS 释药状态。"
                ),
                claim_type="FORECAST",
                metric_refs=[],
                citation_ids=[],
            )
        )

    # Branch 2b: Longitudinal macro area measurement & healing forecast
    if area_requested and gt.healing.latest_area_cm2 is not None:
        meas_src = gt.healing.measurement_provenance
        area_refs: list[MetricReference] = [
            MetricReference(
                metric_key="latest_area_cm2",
                value=gt.healing.latest_area_cm2,
                unit="cm²",
                time_window=window_str,
                stat_type="latest",
                data_source=meas_src,
            ),
            MetricReference(
                metric_key="initial_area_cm2",
                value=gt.healing.initial_area_cm2,
                unit="cm²",
                time_window=window_str,
                stat_type="value",
                data_source=meas_src,
            ),
            MetricReference(
                metric_key="measurement_count",
                value=float(gt.healing.measurement_count),
                unit="次",
                time_window=window_str,
                stat_type="value",
                data_source=meas_src,
            ),
        ]
        area_note = (
            f"最新实测面积 **{gt.healing.latest_area_cm2:.2f} cm²**"
            f"（基线 {gt.healing.initial_area_cm2:.2f} cm²"
        )
        if gt.healing.area_change_pct is not None:
            area_refs.append(
                MetricReference(
                    metric_key="area_change_pct",
                    value=gt.healing.area_change_pct,
                    unit="%",
                    time_window=window_str,
                    stat_type="delta",
                    data_source=meas_src,
                )
            )
            area_note += f"，较基线变化 {gt.healing.area_change_pct:+.1f}%"
        area_note += f"，累计随访 {gt.healing.measurement_count} 次）。"
        if gt.healing.forecast_status == "ZERO_AREA_PENDING_CONFIRMATION":
            area_note += "不再外推剩余愈合天数，请主管医护结合床旁上皮化查体确认临床愈合状态。"
        elif gt.healing.forecast_eligible and gt.healing.predicted_healing_days is not None:
            area_refs.append(
                MetricReference(
                    metric_key="predicted_healing_days",
                    value=gt.healing.predicted_healing_days,
                    unit="天",
                    time_window=window_str,
                    stat_type="value",
                    data_source=meas_src,
                )
            )
            if gt.healing.predicted_healing_range_days is not None:
                lo, hi = gt.healing.predicted_healing_range_days
                area_refs.append(
                    MetricReference(
                        metric_key="predicted_healing_low_days",
                        value=lo,
                        unit="天",
                        time_window=window_str,
                        stat_type="range_low",
                        data_source=meas_src,
                    )
                )
                area_refs.append(
                    MetricReference(
                        metric_key="predicted_healing_high_days",
                        value=hi,
                        unit="天",
                        time_window=window_str,
                        stat_type="range_high",
                        data_source=meas_src,
                    )
                )
                area_note += (
                    " 依据个体纵向测量序列线性外推，预计参考愈合周期约 "
                    f"**{gt.healing.predicted_healing_days:.1f} 天**"
                    f"（区间 {lo:.1f}–{hi:.1f} 天，需持续随访校准）。"
                )
            else:
                area_note += (
                    " 依据个体纵向测量序列线性外推，预计参考愈合周期约 "
                    f"**{gt.healing.predicted_healing_days:.1f} 天**（需持续随访校准）。"
                )
        claims.append(
            DraftClaim(
                statement=area_note,
                claim_type="FORECAST",
                metric_refs=area_refs,
                citation_ids=[],
            )
        )

    # Branch 3: Evidence-backed clinical advice (CARE_ADVICE)
    base_advice = (
        "结合临床指南与项目纳米酶实验证据，"
        "建议持续追踪 pH/ROS 微环境变化并结合床旁查体与检验指标综合调整换药或清创计划。"
    )
    cite_ids = _select_aligned_citation_ids(base_advice, gt.evidences, limit=2)
    cite_suffix = "".join(f"[{cid}]" for cid in cite_ids)
    if cite_ids:
        advice_stmt = (
            f"结合临床指南与项目纳米酶实验证据{cite_suffix}，"
            "建议持续追踪 pH/ROS 微环境变化并结合床旁查体与检验指标综合调整换药或清创计划。"
        )
    else:
        advice_stmt = (
            "当前知识库未检索到直接相关文献依据，建议结合本科室诊疗规范与床旁查体综合决策。"
        )
    claims.append(
        DraftClaim(
            statement=advice_stmt,
            claim_type="CARE_ADVICE",
            metric_refs=[],
            citation_ids=cite_ids,
        )
    )

    # Requested-but-unavailable sub-tasks are disclosed explicitly without fabricated
    # numbers, so a compound question can return its ready parts as PARTIAL.
    limitations: list[tuple[str, str]] = []
    if "healing_forecast" in requested and not gt.healing.forecast_eligible:
        limitations.append(
            (
                "FORECAST",
                "当前个体愈合预测数据不足，未满足预测条件，不输出预计愈合天数；"
                "请补充连续随访测量及有效监测数据。",
            )
        )
    if (
        "healing_forecast" in requested
        and gt.healing.forecast_eligible
        and (gt.healing.forecast_status != "ELIGIBLE" or gt.healing.predicted_healing_days is None)
    ):
        limitations.append(
            (
                "FORECAST",
                "当前面积轨迹暂不支持可靠的个体愈合周期外推，不输出预测天数；"
                "请结合床旁查体并持续随访。",
            )
        )
    if "area_change" in requested and gt.healing.latest_area_cm2 is None:
        limitations.append(("OBSERVATION", "当前缺少创面宏观测量随访，无法计算面积变化。"))
    if "microenv_interpretation" in requested and not gt.trend.metrics:
        limitations.append(("OBSERVATION", "当前窗口无有效微环境读数，无法给出微环境综合解读。"))
    if "intervention_association" in requested and not gt.trend.temporal_associations:
        limitations.append(
            (
                "TREND",
                "当前窗口未找到护理事件前后有效读数配对，无法量化干预时间关联；"
                "仅能说明时间先后的关联，不构成因果证明。",
            )
        )
    if "zfms_activity" in requested and (
        gt.healing.latest_zfms_pod_activity is None or gt.healing.latest_zfms_sod_activity is None
    ):
        limitations.append(
            ("FORECAST", "当前 ZFMs POD/SOD 双酶活性动力学资料不足，暂不输出活性估计。")
        )
    for claim_type, statement in limitations:
        claims.append(
            DraftClaim(
                statement=statement,
                claim_type=claim_type,  # type: ignore[arg-type]
                metric_refs=[],
                citation_ids=[],
            )
        )

    return StructuredClinicalDraft(
        claims=claims,
        summary_md=render_verified_markdown_from_claims(claims, gt),
    )


async def _synthesize_draft_via_llm(
    question: str,
    gt: ClinicalGroundTruth,
    settings: Settings,
    *,
    repair_feedback: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    diagnostics: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
) -> tuple[StructuredClinicalDraft, str]:
    """Buffer a `StructuredClinicalDraft` from LLM, falling back seamlessly to local engine."""
    if not settings.ai_llm_enabled:
        # A deliberately configured local engine is not a failure fallback: leave
        # fallback_reason unset and report only engine_used="local-deterministic-v1".
        return _build_local_clinical_draft(question, gt), "local-deterministic-v1"

    pred_lo = (
        gt.healing.predicted_healing_range_days[0]
        if gt.healing.predicted_healing_range_days is not None
        else None
    )
    pred_hi = (
        gt.healing.predicted_healing_range_days[1]
        if gt.healing.predicted_healing_range_days is not None
        else None
    )

    gt_compact = {
        "wound_code": gt.wound_code,
        "wound_type": gt.wound_type,
        "wound_site": gt.wound_site,
        "role": gt.role.value,
        "context_mode": gt.trend.context_mode,
        "time_window_hours": gt.intent.time_window_hours,
        "valid_count": gt.trend.valid_count,
        "suspect_count": gt.trend.suspect_count,
        "metrics": {
            k: {
                "label": v.label,
                "unit": v.unit,
                "latest": v.latest,
                "mean": v.mean,
                "min": v.min_val,
                "max": v.max_val,
                "direction": v.direction,
            }
            for k, v in gt.trend.metrics.items()
        },
        "temporal_associations": [
            {"title": a.title, "metric_deltas": a.metric_deltas}
            for a in gt.trend.temporal_associations[-2:]
        ],
        "healing": {
            "current_stage": gt.healing.current_stage,
            "model_version": gt.healing.model_version,
            "initial_area_cm2": gt.healing.initial_area_cm2,
            "latest_area_cm2": gt.healing.latest_area_cm2,
            "area_change_pct": gt.healing.area_change_pct,
            "measurement_count": gt.healing.measurement_count,
            "measurement_provenance": gt.healing.measurement_provenance,
            "forecast_eligible": gt.healing.forecast_eligible,
            "forecast_status": gt.healing.forecast_status,
            "predicted_healing_days": gt.healing.predicted_healing_days,
            "predicted_healing_low_days": pred_lo,
            "predicted_healing_high_days": pred_hi,
            "lacs_release_rate_pct": gt.healing.latest_lacs_release_rate_pct,
            "cumulative_lacs_release_pct": gt.healing.cumulative_lacs_release_pct,
            "zfms_pod_activity": gt.healing.latest_zfms_pod_activity,
            "zfms_sod_activity": gt.healing.latest_zfms_sod_activity,
            "risk_score": gt.healing.latest_risk_score,
        },
        "citations": [
            {
                "citation_id": ev.citation_id,
                "title": ev.title,
                "content_scope": ev.content_scope,
                "范围": {"ABSTRACT_ONLY": "仅摘要", "METADATA_ONLY": "仅元数据"}.get(
                    ev.content_scope, "全文"
                ),
                "assertions": ev.supported_assertions[:2],
            }
            for ev in gt.evidences
        ],
    }

    system_prompt = (
        "You are the clinical wound decision synthesizer for Weimei Zhihu. "
        "Use metadata only for bibliographic facts. Never claim full-text review from an abstract. "
        "Keep thinking very brief. Output ONLY compact valid JSON matching: "
        '{"claims": [{"statement": str, "claim_type": '
        '"OBSERVATION"|"TREND"|"FORECAST"|"CARE_ADVICE", '
        '"metric_refs": [{"metric_key": str, "value": float, "unit": str, '
        '"time_window": str, "stat_type": '
        '"latest"|"mean"|"min"|"max"|"value"|"delta"|"range_low"|"range_high", '
        '"data_source": str|null, "model_version": str|null}], '
        '"citation_ids": [int]}], "summary_md": str}. '
        "Valid metric_key values: "
        "(1) telemetry: ph, ros, glucose, temp, humidity, conductivity "
        "(stat_type: latest|mean|min|max|delta); "
        "(2) macro/forecast: initial_area_cm2, latest_area_cm2, area_change_pct, "
        "predicted_healing_days, predicted_healing_low_days, predicted_healing_high_days, "
        "measurement_count; "
        "(3) LACS/ZFMs kinetics (set model_version to healing.model_version): "
        "lacs_release_rate_pct, cumulative_lacs_release_pct, zfms_pod_activity, "
        "zfms_sod_activity, risk_score. "
        "Include 2-5 concise claims and concise Chinese Markdown in summary_md. "
        "Strict rules: (1) claims MUST be non-empty; every clinical figure in any claim "
        "or summary_md MUST be declared in claim.metric_refs with exact GroundTruth value, "
        "unit, and accurate stat_type (never label mean as latest or vice versa); "
        "(2) CARE_ADVICE without measurements may leave metric_refs empty; "
        "(3) Every [n] citation in text MUST exist in GroundTruth citations AND be listed "
        "in the corresponding claim.citation_ids; "
        "(4) Never make definitive diagnoses, prescription dosing orders, "
        "causal proof claims, or fixed -40% individual healing forecasts; "
        "(5) If role=PATIENT, keep advice strictly home-care safe with SOS reminder. "
        "Field mapping (use exact GroundTruth values): telemetry metric_key=ph→unit 'pH', "
        "ros→'μmol/L', glucose→'mmol/L', temp→'°C', humidity→'%', conductivity→'mS/cm'; "
        "latest/mean/min/max stat_type maps to the same GroundTruth metric field. "
        "Macro: initial_area_cm2/latest_area_cm2→'cm²', area_change_pct→'%' (stat_type "
        "delta), measurement_count→'次'; predicted_healing_days→'天' only when "
        "forecast_eligible=true and forecast_status='ELIGIBLE'. Kinetics: "
        "lacs_release_rate_pct, cumulative_lacs_release_pct, zfms_pod_activity, "
        "zfms_sod_activity→'%', risk_score→'分', with model_version=healing.model_version. "
        "time_window must equal the exact configured window (e.g. '48h'); data_source "
        "must equal context_mode-appropriate GroundTruth provenance. "
        'Canonical example JSON: {"claims":[{"statement":"最新 pH 7.02 pH，均值 7.00 pH。",'
        '"claim_type":"OBSERVATION","metric_refs":[{"metric_key":"ph",'
        '"value":7.02,"unit":"pH","time_window":"48h","stat_type":'
        '"latest","data_source":"SIMULATOR","model_version":null}],'
        '"citation_ids":[]}],"summary_md":"最新 pH 7.02 pH。"}. '
        "For compound requested_tasks, emit claims for the ready sub-tasks and state a "
        "non-numeric Chinese limitation sentence for unavailable sub-tasks (never "
        "fabricate a predicted healing duration or other missing values). Keep numbers minimal."
    )
    user_msg = (
        f"Question: {question}\nGroundTruth JSON:\n{json.dumps(gt_compact, ensure_ascii=False)}"
    )
    if repair_feedback:
        user_msg += f"\nPrevious draft failed verification. Fix strictly:\n{repair_feedback}"

    payload = {
        "model": settings.ai_model,
        "temperature": 0.1,
        "max_tokens": settings.ai_max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.ai_api_key}",
        "Content-Type": "application/json",
    }
    effective_timeout = (
        timeout_seconds if timeout_seconds is not None else settings.ai_timeout_seconds
    )
    try:
        async with httpx.AsyncClient(
            timeout=effective_timeout,
            transport=transport,
        ) as client:
            resp = await client.post(
                f"{settings.ai_base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            raw_content = resp.json()["choices"][0]["message"].get("content") or ""
            cleaned = re.sub(
                r"^```(?:json)?|```$", "", raw_content.strip(), flags=re.MULTILINE
            ).strip()
            start_idx = cleaned.find("{")
            end_idx = cleaned.rfind("}")
            if start_idx != -1 and end_idx > start_idx:
                cleaned = cleaned[start_idx : end_idx + 1]
            draft = StructuredClinicalDraft.model_validate(json.loads(cleaned))
            # Valid JSON with empty claims/prose flows through the normal verifier so
            # the existing one-shot silent repair retry is preserved before local fallback.
            return draft, settings.ai_model
    except Exception as exc:
        if diagnostics is not None:
            if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
                diagnostics["fallback_reason"] = (
                    "在线模型请求超时，已切换本地确定性引擎并重新通过五层校验"
                )
            elif isinstance(exc, httpx.HTTPError):
                diagnostics["fallback_reason"] = (
                    "在线模型服务异常，已切换本地确定性引擎并重新通过五层校验"
                )
            else:
                diagnostics["fallback_reason"] = (
                    "在线模型输出格式异常，已切换本地确定性引擎并重新通过五层校验"
                )
        logger.warning(
            "ai_draft_llm_fallback_local",
            exc_type=type(exc).__name__,
            error=str(exc),
        )
        return _build_local_clinical_draft(question, gt), "local-deterministic-v1"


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
    """Collect all three evidence branches and drain siblings on failure or cancellation."""
    effective_source_policy = source_policy
    if source_policy == "auto":
        # A demo-only source policy override is permitted only for a fully isolated
        # simulated wound: simulated patient, zero real telemetry, and explicitly
        # marked one-click initialized SIMULATOR follow-up measurements. Everything
        # else keeps the original auto policy and data_provenance isolation.
        async with db.sessionmaker() as probe_session:
            patient_is_simulated = await probe_session.scalar(
                select(Patient.is_simulated)
                .join(Wound, Wound.patient_id == Patient.id)
                .where(Wound.id == wound.id)
            )
            if patient_is_simulated:
                has_real_telemetry = await probe_session.scalar(
                    select(SensorReading.id)
                    .join(MS, MS.id == SensorReading.session_id)
                    .where(
                        MS.wound_id == wound.id,
                        SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
                    )
                    .limit(1)
                )
                has_initialized_followup = await probe_session.scalar(
                    select(WoundMeasurement.id)
                    .where(
                        WoundMeasurement.wound_id == wound.id,
                        WoundMeasurement.data_source == "SIMULATOR",
                        WoundMeasurement.notes.like(f"{DEMO_INIT_NOTES_PREFIX}%"),
                    )
                    .limit(1)
                )
                if has_real_telemetry is None and has_initialized_followup is not None:
                    effective_source_policy = "demo_sim_only"

    async def _branch_trend() -> TrendAnalysisResult:
        async with db.sessionmaker() as s:
            return await analyze_wound_trends(
                s,
                wound_id=wound.id,
                time_window_hours=intent.time_window_hours,
                source_policy=effective_source_policy,
            )

    async def _branch_healing() -> HealingAssessmentResult:
        async with db.sessionmaker() as s:
            return await analyze_wound_healing(
                s,
                wound_id=wound.id,
                source_policy=effective_source_policy,
            )

    async def _branch_rag() -> list[LiteratureEvidence]:
        async with db.sessionmaker() as s:
            rag_query = " ".join(intent.rag_keywords) or wound.wound_type
            return await retrieve_evidence(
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

    # Reconcile recent 24h valid reading sufficiency into HealingAssessmentResult
    if trend_res.recent_24h_valid_count < 3:
        msg = (
            "近 24 小时有效 (VALID) 遥测样本不足 3 条"
            f"（当前仅 {trend_res.recent_24h_valid_count} 条）"
        )
        if msg not in healing_res.missing_sufficiency_items:
            healing_res.missing_sufficiency_items.append(msg)
        healing_res.forecast_eligible = False
        healing_res.forecast_status = "INSUFFICIENT_DATA"
        healing_res.predicted_healing_days = None
        healing_res.predicted_healing_range_days = None

    return trend_res, healing_res, evidences


_RECOVERABLE_LLM_FAILURES = frozenset({"FORMAT_ERROR", "NUMERIC_BINDING"})
LOCAL_ENGINE = "local-deterministic-v1"


def _verification_with_engine(
    verification: VerificationResult,
    *,
    engine_used: str,
    fallback_reason: str | None,
) -> VerificationResult:
    """Attach engine provenance after verification (never before a verdict exists)."""
    return verification.model_copy(
        update={"engine_used": engine_used, "fallback_reason": fallback_reason}
    )


def _try_local_deterministic_fallback(
    verification: VerificationResult,
    *,
    question: str,
    gt: ClinicalGroundTruth,
    model_used: str,
    fallback_reason: str | None,
) -> tuple[VerificationResult, str, str | None]:
    """Regenerate safely with local GroundTruth engine only for recoverable LLM faults.

    A full re-verification always runs. Data insufficiency and L5 clinical-scope
    failures are never eligible and therefore cannot be bypassed.
    """
    if (
        verification.status == VerificationStatus.FAILED
        and verification.failure_category in _RECOVERABLE_LLM_FAILURES
        and model_used != LOCAL_ENGINE
    ):
        local_draft = _build_local_clinical_draft(question, gt)
        local_verification = verify_clinical_draft(local_draft, gt)
        category_reason = (
            "在线模型输出格式异常，已切换本地确定性引擎并重新通过五层校验"
            if verification.failure_category == "FORMAT_ERROR"
            else "在线模型结构化绑定未通过，已切换本地确定性引擎并重新通过五层校验"
        )
        return (
            local_verification,
            LOCAL_ENGINE,
            fallback_reason or category_reason,
        )
    return verification, model_used, fallback_reason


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
    """Run the 5-layer gate with a failure-aware, latency-bounded repair policy."""
    started = time.perf_counter()
    verification = verify_clinical_draft(draft, gt, simulate_internal_error=simulate_internal_error)
    initial_status = verification.status
    initial_failure = verification.failure_category

    # Recoverable output failures already have a complete deterministic replacement
    # path. Run it before the online-repair branch so it never pays for an extra LLM
    # round-trip that the existing fallback would discard anyway.
    verification, model_used, fallback_reason = _try_local_deterministic_fallback(
        verification,
        question=question,
        gt=gt,
        model_used=model_used,
        fallback_reason=fallback_reason,
    )

    repair_retries = 0
    repair_ms = 0
    if (
        verification.status == VerificationStatus.FAILED
        and settings.ai_max_repair_retries > 0
        and settings.ai_llm_enabled
        and model_used != LOCAL_ENGINE
    ):
        repair_retries = 1
        failed_feedback = "；".join(
            layer.message for layer in verification.layers if not layer.passed
        )
        repair_diagnostics: dict[str, str] = {}
        repair_started = time.perf_counter()
        repaired_draft, model_used = await _synthesize_draft_via_llm(
            question,
            gt,
            settings,
            repair_feedback=failed_feedback,
            transport=transport,
            diagnostics=repair_diagnostics,
            timeout_seconds=min(settings.ai_repair_timeout_seconds, settings.ai_timeout_seconds),
        )
        repair_ms = max(1, int((time.perf_counter() - repair_started) * 1000))
        fallback_reason = repair_diagnostics.get("fallback_reason")
        verification = verify_clinical_draft(repaired_draft, gt)
        verification, model_used, fallback_reason = _try_local_deterministic_fallback(
            verification,
            question=question,
            gt=gt,
            model_used=model_used,
            fallback_reason=fallback_reason,
        )

    verification = _verification_with_engine(
        verification, engine_used=model_used, fallback_reason=fallback_reason
    )
    logger.info(
        "ai_verification_completed",
        initial_status=initial_status.value,
        initial_failure_category=initial_failure,
        repair_retry_count=repair_retries,
        repair_ms=repair_ms,
        total_ms=max(1, int((time.perf_counter() - started) * 1000)),
        final_status=verification.status.value,
        engine_used=model_used,
    )
    return verification, model_used, repair_retries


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
    gt = ClinicalGroundTruth(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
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

    verify_step_status = (
        "done"
        if verification.status == VerificationStatus.PASSED
        else (
            "warn"
            if verification.status in {VerificationStatus.PARTIAL, VerificationStatus.CORRECTED}
            else "error"
        )
    )
    _record_step("verify", verify_step_status, max(1, int((time.perf_counter() - t4) * 1000)))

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


_STREAM_ERRORS = {
    "session_mismatch": "AI 对话会话与当前用户或创面不匹配，未保存本次内容。",
    "evidence_error": "监测资料或文献查询失败，请稍后重试。",
    "chart_error": "分析图表生成失败，请重试。",
    "verification_error": "分析内容未能完成核验，请重试。",
    "persistence_error": "本次分析未能保存，请稍后重试。",
    "pipeline_error": "分析请求中断，请重试。",
}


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
    if ai_session_id is not None:
        try:
            async with db.sessionmaker() as check_session:
                await validate_ai_session_binding(
                    check_session,
                    ai_session_id=ai_session_id,
                    user_id=current_user.user_id,
                    wound_id=wound.id,
                )
        except (AiSessionNotFoundError, AiSessionWoundMismatchError):
            yield _format_sse(
                "error",
                {
                    "code": "session_mismatch",
                    "stage": "intent",
                    "message": _STREAM_ERRORS["session_mismatch"],
                    "persisted": False,
                    "terminal": True,
                },
            )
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
        gt = ClinicalGroundTruth(
            wound_id=wound.id,
            wound_code=wound.wound_code,
            wound_type=wound.wound_type,
            wound_site=wound.wound_site,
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

        verify_step_status = (
            "done"
            if verification.status == VerificationStatus.PASSED
            else (
                "warn"
                if verification.status in {VerificationStatus.PARTIAL, VerificationStatus.CORRECTED}
                else "error"
            )
        )
        yield _step_event(4, verify_step_status, max(1, int((time.perf_counter() - t4) * 1000)))

        active_stage_idx = 5
        code = "chart_error"
        charts = build_whitelisted_charts(gt)
        chart_event = _format_sse("charts", {"charts": charts})
        code = "pipeline_error"
        citations_payload = [ev.model_dump(mode="json") for ev in evidences]
        citation_event = _format_sse("citations", {"citations": citations_payload})

        # === STRICT VERIFY-BEFORE-EMIT ORDER ===
        # 1) Emit `verification` FIRST (before any response text!)
        ver_payload = verification.model_dump(mode="json")
        ver_payload["repair_retry_count"] = repair_retry_count
        yield _format_sse("verification", ver_payload)

        # 2) Emit `verified_chunk` ONLY with verified_markdown
        full_md = verification.verified_markdown
        chunk_size = 120
        for idx in range(0, max(1, len(full_md)), chunk_size):
            piece = full_md[idx : idx + chunk_size]
            yield _format_sse(
                "verified_chunk",
                {
                    "delta": piece,
                    "accumulated": full_md[: idx + chunk_size],
                },
            )

        # 3) Emit `charts`
        yield chart_event

        # 4) Emit `citations`
        yield citation_event

        # Persist session & messages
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
        # 5) Emit `done`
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
        for task in pending_tasks:
            if not task.done():
                task.cancel()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)


async def _persist_chat_turn(
    db: DatabaseManager,
    *,
    user_id: int,
    wound_id: int,
    ai_session_id: int | None,
    question: str,
    verification: VerificationResult,
    pipeline_trace: list[dict[str, Any]],
    charts: list[dict[str, Any]],
    citations: list[dict[str, Any]],
    model_used: str,
    archive_snapshot: ReportArchiveSnapshot | None = None,
) -> tuple[int, int]:
    async with db.sessionmaker() as session:
        ai_sess: AiSession | None = None
        if ai_session_id is not None:
            # Persistence-time triple check: never fall back to creating a fresh session when
            # an explicit id is missing, belongs to another user, or points at another wound.
            ai_sess = await validate_ai_session_binding(
                session,
                ai_session_id=ai_session_id,
                user_id=user_id,
                wound_id=wound_id,
            )
        else:
            ai_sess = AiSession(
                user_id=user_id,
                wound_id=wound_id,
                title=question.strip()[:60] or "临床辅助分析",
            )
            session.add(ai_sess)
            await session.flush()
        ai_sess.updated_at = now_mysql_naive()

        user_msg = AiMessage(
            ai_session_id=ai_sess.id,
            role="user",
            content=question,
            verification_status=VerificationStatus.PASSED.value,
            model_used="user",
        )
        session.add(user_msg)

        verification_payload = verification.model_dump(mode="json")
        if archive_snapshot is not None:
            # Same-run report fields; internal archival metadata is stripped before a report row.
            verification_payload["report_archive"] = archive_snapshot.model_dump(mode="json")
        assistant_msg = AiMessage(
            ai_session_id=ai_sess.id,
            role="assistant",
            content=verification.verified_markdown,
            verification_status=verification.status.value,
            pipeline_trace_json=json.dumps(pipeline_trace, ensure_ascii=False),
            charts_json=json.dumps(charts, ensure_ascii=False),
            verification_json=json.dumps(verification_payload, ensure_ascii=False),
            citations_json=json.dumps(citations, ensure_ascii=False),
            model_used=model_used,
        )
        session.add(assistant_msg)
        # Read generated IDs before commit. A post-commit refresh can fail after a durable write.
        await session.flush()
        ids = (ai_sess.id, assistant_msg.id)
        await session.commit()
        return ids


RISK_SCORE_UNAVAILABLE_REASON = (
    "当前监测会话暂无符合数据来源与质控要求的有效动力学评估，感染风险暂不可用"
)


def _build_report_archive_snapshot(healing: HealingAssessmentResult) -> ReportArchiveSnapshot:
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


def _build_prepared_formal_report(gt: ClinicalGroundTruth) -> PreparedReportSnapshot:
    """Complete every formal-report task locally on the same evidence, then verify it."""
    report_intent = gt.intent.model_copy(
        update={
            "requested_tasks": list(ALL_CLINICAL_TASKS),
            "recommended_charts": ["microenv_trend", "lacs_kinetics", "area_healing"],
            "requires_forecast": True,
        }
    )
    formal_gt = gt.model_copy(update={"intent": report_intent})
    draft = _build_local_clinical_draft("生成完整结构化 AI 临床诊断报告", formal_gt)
    verification = verify_clinical_draft(draft, formal_gt)
    verification = _verification_with_engine(
        verification, engine_used=LOCAL_ENGINE, fallback_reason=None
    )
    return PreparedReportSnapshot(
        summary_md=verification.verified_markdown,
        verification=verification,
        charts=build_whitelisted_charts(formal_gt),
        citations=[ev.model_dump(mode="json") for ev in formal_gt.evidences],
        model_used=LOCAL_ENGINE,
    )


def _archive_snapshot_for_turn(
    gt: ClinicalGroundTruth, verification: VerificationResult
) -> ReportArchiveSnapshot | None:
    """Prepare a verified formal report snapshot for every eligible doctor answer."""
    if gt.role != UserRole.DOCTOR or verification.status not in _ARCHIVABLE_REPORT_STATUSES:
        return None
    if not verification.verified_markdown.strip():
        return None
    snapshot = _build_report_archive_snapshot(gt.healing)
    if set(ALL_CLINICAL_TASKS).issubset(gt.intent.requested_tasks):
        return snapshot
    prepared = _build_prepared_formal_report(gt)
    if (
        prepared.verification.status not in _ARCHIVABLE_REPORT_STATUSES
        or not prepared.summary_md.strip()
    ):
        return None
    return snapshot.model_copy(update={"version": 2, "prepared_report": prepared})


def _load_json_object(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _message_verification_for_read(raw: str | None) -> dict[str, Any]:
    """Never expose internal archival snapshots in chat-history API payloads."""
    payload = _load_json_object(raw)
    payload.pop("report_archive", None)
    return payload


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


def _local_formal_report_intent(wound_type: str) -> IntentPlan:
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
    report_question = (
        f"请生成创面 {wound.wound_code}（{wound.wound_site}）的综合微环境评估、"
        "4% LACS/ZFMs 动力学分析与愈合随访报告。"
    )
    if fast_local:
        bundle = await execute_verified_pipeline(
            db,
            wound=wound,
            question=report_question,
            current_user=doctor,
            settings=settings,
            transport=transport,
            intent_override=_local_formal_report_intent(wound.wound_type),
            force_local_draft=True,
            rag_mode_override="BM25_ONLY",
        )
    else:
        bundle = await execute_verified_pipeline(
            db,
            wound=wound,
            question=report_question,
            current_user=doctor,
            settings=settings,
            transport=transport,
        )
    if fast_local and (
        bundle.verification.status not in _ARCHIVABLE_REPORT_STATUSES
        or not bundle.verification.verified_markdown.strip()
    ):
        raise AiMessageArchiveUnavailableError("AI message archive snapshot is unavailable")
    snapshot = _build_report_archive_snapshot(bundle.ground_truth.healing)
    risk_meta = snapshot.risk_score_meta
    ver_dict = bundle.verification.model_dump(mode="json")
    ver_dict["risk_score_meta"] = risk_meta.model_dump(mode="json")
    if source_ai_message_id is not None:
        ver_dict["source_ai_message_id"] = source_ai_message_id
        # MySQL multi-worker safety: recheck under the wound row lock before inserting.
        await session.scalar(select(Wound.id).where(Wound.id == wound.id).with_for_update())
        existing_reports = list(
            (
                await session.scalars(
                    select(AiReport)
                    .where(AiReport.wound_id == wound.id)
                    .order_by(AiReport.id.asc())
                    .with_for_update()
                )
            ).all()
        )
        for existing in existing_reports:
            if (
                _load_json_object(existing.verification_json).get("source_ai_message_id")
                == source_ai_message_id
            ):
                await session.commit()
                reports = await list_wound_reports(session, wound.id)
                match = next((row for row in reports if row.id == existing.id), None)
                if match is not None:
                    return match
                raise AiMessageArchiveUnavailableError("AI message archive snapshot is unavailable")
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
    if verified_status not in _ARCHIVABLE_REPORT_STATUSES or not message.content.strip():
        raise AiMessageArchiveUnavailableError("AI message is not eligible for archival")

    # Serialize archive retries per wound so one source message maps to exactly one report.
    await session.scalar(select(Wound.id).where(Wound.id == wound.id).with_for_update())
    existing_reports = list(
        (
            await session.scalars(
                select(AiReport)
                .where(AiReport.wound_id == wound.id)
                .order_by(AiReport.id.asc())
                .with_for_update()
            )
        ).all()
    )
    for existing in existing_reports:
        if _load_json_object(existing.verification_json).get("source_ai_message_id") == message.id:
            await session.commit()
            reports = await list_wound_reports(session, wound.id)
            match = next((row for row in reports if row.id == existing.id), None)
            if match is not None:
                return match
            raise AiMessageArchiveUnavailableError("AI message archive snapshot is unavailable")

    verification_payload = _load_json_object(message.verification_json)
    snapshot_raw = verification_payload.pop("report_archive", None)
    snapshot: ReportArchiveSnapshot | None = None
    if isinstance(snapshot_raw, dict):
        try:
            snapshot = ReportArchiveSnapshot.model_validate(snapshot_raw)
        except (ValidationError, TypeError, ValueError):
            snapshot = None
    if snapshot is None:
        # Commit the lock before the route performs local deterministic regeneration.
        await session.commit()
        return None

    charts_payload: list[dict[str, Any]]
    citations_payload: list[dict[str, Any]]
    if snapshot.prepared_report is not None:
        prepared = snapshot.prepared_report
        if (
            prepared.verification.status not in _ARCHIVABLE_REPORT_STATUSES
            or not prepared.summary_md.strip()
        ):
            await session.commit()
            return None
        report_verification = prepared.verification.model_dump(mode="json")
        report_status = prepared.verification.status
        summary_md = prepared.summary_md
        charts_payload = prepared.charts
        citations_payload = prepared.citations
        report_model_used = prepared.model_used
    else:
        try:
            charts = json.loads(message.charts_json or "[]")
            citations = json.loads(message.citations_json or "[]")
        except (TypeError, ValueError):
            await session.commit()
            return None
        if not isinstance(charts, list) or not isinstance(citations, list):
            await session.commit()
            return None
        charts_payload = charts
        citations_payload = citations
        report_verification = verification_payload
        report_status = verified_status
        summary_md = message.content
        report_model_used = message.model_used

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
        verification_status=report_status.value,
        summary_md=summary_md,
        charts_json=json.dumps(charts_payload, ensure_ascii=False),
        verification_json=json.dumps(report_verification, ensure_ascii=False),
        citations_json=json.dumps(citations_payload, ensure_ascii=False),
        model_used=report_model_used,
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)
    return _report_response_from_row(
        report,
        verification=report_verification,
        charts=charts_payload,
        citations=citations_payload,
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


async def _annotate_citation_availability(session: AsyncSession, citation_lists: list[Any]) -> None:
    refs = [ref for group in citation_lists for ref in group]

    def key(ref: Any) -> int | None:
        value = ref.get("doc_id") if isinstance(ref, dict) else ref.doc_id
        return value if isinstance(value, int) else None

    ids = {key(ref) for ref in refs if key(ref) is not None}
    if not ids:
        return
    active = set(
        await session.scalars(
            select(KnowledgeDoc.id).where(
                KnowledgeDoc.id.in_(ids), KnowledgeDoc.is_deleted.is_(False)
            )
        )
    )
    for ref in refs:
        if key(ref) is None:
            continue
        removed = key(ref) not in active
        label = "原文献已移出知识库" if removed else None
        if isinstance(ref, dict):
            ref.update(source_removed=removed, source_status_label=label)
        else:
            ref.source_removed, ref.source_status_label = removed, label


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
    await _annotate_citation_availability(session, [row.citations for row in results])
    return results


async def delete_user_ai_session(
    session: AsyncSession,
    *,
    ai_session_id: int,
    user_id: int,
) -> None:
    """Permanently delete one AI conversation owned by `user_id` and all of its turns."""
    try:
        owned_id = await session.scalar(
            select(AiSession.id)
            .where(AiSession.id == ai_session_id, AiSession.user_id == user_id)
            .with_for_update()
        )
        if owned_id is None:
            raise AiSessionNotFoundError("AI conversation session not found")
        await session.execute(
            delete(AiMessage)
            .where(AiMessage.ai_session_id == ai_session_id)
            .execution_options(synchronize_session=False)
        )
        result = await session.execute(
            delete(AiSession)
            .where(AiSession.id == ai_session_id, AiSession.user_id == user_id)
            .execution_options(synchronize_session=False)
        )
        if not isinstance(result, CursorResult) or result.rowcount != 1:
            raise AiSessionNotFoundError("AI conversation session not found")
        await session.commit()
    except Exception:
        await session.rollback()
        raise


async def list_user_ai_sessions(
    session: AsyncSession,
    user_id: int,
    *,
    wound_id: int | None = None,
) -> list[AiSessionResponse]:
    """List historical AI conversation sessions and turns owned by `user_id`."""
    stmt = select(AiSession).where(AiSession.user_id == user_id)
    if wound_id is not None:
        stmt = stmt.where(AiSession.wound_id == wound_id)
    sessions = list(
        (await session.scalars(stmt.order_by(desc(AiSession.updated_at), desc(AiSession.id)))).all()
    )
    results: list[AiSessionResponse] = []
    for s in sessions:
        msgs = list(
            (
                await session.scalars(
                    select(AiMessage)
                    .where(AiMessage.ai_session_id == s.id)
                    .order_by(AiMessage.created_at.asc(), AiMessage.id.asc())
                )
            ).all()
        )
        results.append(
            AiSessionResponse(
                id=s.id,
                user_id=s.user_id,
                wound_id=s.wound_id,
                title=s.title,
                created_at=s.created_at,
                updated_at=s.updated_at,
                messages=[
                    AiMessageResponse(
                        id=m.id,
                        ai_session_id=m.ai_session_id,
                        role=m.role,
                        content=m.content,
                        verification_status=VerificationStatus(m.verification_status),
                        pipeline_trace=(
                            json.loads(m.pipeline_trace_json) if m.pipeline_trace_json else []
                        ),
                        charts=json.loads(m.charts_json) if m.charts_json else [],
                        verification=_message_verification_for_read(m.verification_json),
                        citations=json.loads(m.citations_json) if m.citations_json else [],
                        model_used=m.model_used,
                        created_at=m.created_at,
                    )
                    for m in msgs
                ],
            )
        )
    await _annotate_citation_availability(
        session, [msg.citations for row in results for msg in row.messages]
    )
    return results
