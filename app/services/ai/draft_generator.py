"""Shared structured clinical draft synthesis (local deterministic + buffered LLM)."""

import json
import re
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.services.ai.schemas import DraftClaim, MetricReference, StructuredClinicalDraft
from app.services.ai.sufficiency import legacy_requested_tasks
from app.services.ai.verifier import (
    ClinicalGroundTruth,
    render_verified_markdown_from_claims,
    topics_align,
)
from app.services.rag.schemas import LiteratureEvidence

logger = get_logger(__name__)

LOCAL_ENGINE = "local-deterministic-v1"

_LLM_DRAFT_SYSTEM_PROMPT = (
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


def select_aligned_citation_ids(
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


def _build_patient_clinical_draft(
    question: str,
    gt: ClinicalGroundTruth,
    window_str: str,
) -> StructuredClinicalDraft:
    """Build deterministic GroundTruth-grounded draft for `UserRole.PATIENT`."""
    claims: list[DraftClaim] = []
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
    patient_cites = select_aligned_citation_ids(care_stmt, gt.evidences, limit=1)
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


def _build_clinician_telemetry_claims(
    gt: ClinicalGroundTruth,
    window_str: str,
) -> list[DraftClaim]:
    """Build clinician microenvironment observation and temporal-association claims."""
    if not gt.trend.metrics:
        return []
    claims: list[DraftClaim] = []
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
        dir_cn = {"rising": "上升", "falling": "下降", "stable": "平稳"}.get(stat.direction, "平稳")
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
    return claims


def _build_clinician_kinetics_claim(
    gt: ClinicalGroundTruth,
    window_str: str,
) -> DraftClaim:
    """Build clinician 4% LACS / ZFMs kinetics assessment claim (bound with `model_version`)."""
    if gt.healing.latest_lacs_release_rate_pct is None:
        return DraftClaim(
            statement=(
                "当前监测会话暂无有效动力学推演记录，感染风险评估暂不可用，"
                "建议待有效遥测接入后复核 4% LACS 释药状态。"
            ),
            claim_type="FORECAST",
            metric_refs=[],
            citation_ids=[],
        )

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
    return DraftClaim(
        statement=kin_stmt,
        claim_type="FORECAST",
        metric_refs=kin_refs,
        citation_ids=[],
    )


def _build_clinician_area_claim(
    gt: ClinicalGroundTruth,
    window_str: str,
) -> DraftClaim | None:
    """Build longitudinal macro area measurement and healing forecast claim."""
    if gt.healing.latest_area_cm2 is None:
        return None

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
    return DraftClaim(
        statement=area_note,
        claim_type="FORECAST",
        metric_refs=area_refs,
        citation_ids=[],
    )


def _build_clinician_advice_claim(gt: ClinicalGroundTruth) -> DraftClaim:
    """Build evidence-backed clinical advice claim (`CARE_ADVICE`)."""
    base_advice = (
        "结合临床指南与项目纳米酶实验证据，"
        "建议持续追踪 pH/ROS 微环境变化并结合床旁查体与检验指标综合调整换药或清创计划。"
    )
    cite_ids = select_aligned_citation_ids(base_advice, gt.evidences, limit=2)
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
    return DraftClaim(
        statement=advice_stmt,
        claim_type="CARE_ADVICE",
        metric_refs=[],
        citation_ids=cite_ids,
    )


def _build_clinician_limitation_claims(
    gt: ClinicalGroundTruth,
    requested: set[str],
) -> list[DraftClaim]:
    """Disclose requested-but-unavailable sub-tasks explicitly without fabricated numbers."""
    forecast_missing_trajectory = (
        gt.healing.forecast_status != "ELIGIBLE" or gt.healing.predicted_healing_days is None
    )
    zfms_incomplete = (
        gt.healing.latest_zfms_pod_activity is None or gt.healing.latest_zfms_sod_activity is None
    )
    rules: tuple[tuple[str, bool, str, str], ...] = (
        (
            "healing_forecast",
            not gt.healing.forecast_eligible,
            "FORECAST",
            "当前个体愈合预测数据不足，未满足预测条件，不输出预计愈合天数；"
            "请补充连续随访测量及有效监测数据。",
        ),
        (
            "healing_forecast",
            gt.healing.forecast_eligible and forecast_missing_trajectory,
            "FORECAST",
            "当前面积轨迹暂不支持可靠的个体愈合周期外推，不输出预测天数；"
            "请结合床旁查体并持续随访。",
        ),
        (
            "area_change",
            gt.healing.latest_area_cm2 is None,
            "OBSERVATION",
            "当前缺少创面宏观测量随访，无法计算面积变化。",
        ),
        (
            "microenv_interpretation",
            not gt.trend.metrics,
            "OBSERVATION",
            "当前窗口无有效微环境读数，无法给出微环境综合解读。",
        ),
        (
            "intervention_association",
            not gt.trend.temporal_associations,
            "TREND",
            "当前窗口未找到护理事件前后有效读数配对，无法量化干预时间关联；"
            "仅能说明时间先后的关联，不构成因果证明。",
        ),
        (
            "zfms_activity",
            zfms_incomplete,
            "FORECAST",
            "当前 ZFMs POD/SOD 双酶活性动力学资料不足，暂不输出活性估计。",
        ),
    )
    return [
        DraftClaim(
            statement=statement,
            claim_type=claim_type,  # type: ignore[arg-type]
            metric_refs=[],
            citation_ids=[],
        )
        for task_name, is_unavailable, claim_type, statement in rules
        if task_name in requested and is_unavailable
    ]


def build_local_clinical_draft(
    question: str,
    gt: ClinicalGroundTruth,
) -> StructuredClinicalDraft:
    """Deterministic GroundTruth-grounded draft synthesis (zero-network offline fallback)."""
    window_str = f"{gt.intent.time_window_hours}h"
    if gt.role == UserRole.PATIENT:
        return _build_patient_clinical_draft(question, gt, window_str)

    requested = set(gt.intent.requested_tasks or legacy_requested_tasks(gt.intent))
    telemetry_requested = bool(requested & {"microenv_interpretation", "infection_trend"})
    kinetics_requested = bool(requested & {"lacs_release", "zfms_activity"})
    area_requested = bool(requested & {"area_change", "healing_forecast"})

    claims: list[DraftClaim] = []
    if telemetry_requested:
        claims.extend(_build_clinician_telemetry_claims(gt, window_str))
    if kinetics_requested:
        claims.append(_build_clinician_kinetics_claim(gt, window_str))
    if area_requested:
        area_claim = _build_clinician_area_claim(gt, window_str)
        if area_claim is not None:
            claims.append(area_claim)
    claims.append(_build_clinician_advice_claim(gt))
    claims.extend(_build_clinician_limitation_claims(gt, requested))

    return StructuredClinicalDraft(
        claims=claims,
        summary_md=render_verified_markdown_from_claims(claims, gt),
    )


def _build_ground_truth_compact_payload(gt: ClinicalGroundTruth) -> dict[str, Any]:
    """Serialize the compact GroundTruth JSON sent to the LLM synthesizer."""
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
    return {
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


def _extract_json_object_text(raw_content: str) -> str:
    """Strip Markdown code fences and isolate the outermost JSON object from LLM text."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw_content.strip(), flags=re.MULTILINE).strip()
    start_idx = cleaned.find("{")
    end_idx = cleaned.rfind("}")
    if start_idx != -1 and end_idx > start_idx:
        return cleaned[start_idx : end_idx + 1]
    return cleaned


def _classify_llm_fallback_reason(exc: Exception) -> str:
    """Map an LLM synthesis exception to the standardized Chinese fallback reason."""
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "在线模型请求超时，已切换本地确定性引擎并重新通过五层校验"
    if isinstance(exc, httpx.HTTPError):
        return "在线模型服务异常，已切换本地确定性引擎并重新通过五层校验"
    return "在线模型输出格式异常，已切换本地确定性引擎并重新通过五层校验"


async def synthesize_draft_via_llm(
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
        return build_local_clinical_draft(question, gt), LOCAL_ENGINE

    gt_compact = _build_ground_truth_compact_payload(gt)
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
            {"role": "system", "content": _LLM_DRAFT_SYSTEM_PROMPT},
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
            cleaned = _extract_json_object_text(raw_content)
            draft = StructuredClinicalDraft.model_validate(json.loads(cleaned))
            # Valid JSON with empty claims/prose flows through the normal verifier so
            # the existing one-shot silent repair retry is preserved before local fallback.
            return draft, settings.ai_model
    except Exception as exc:
        if diagnostics is not None:
            diagnostics["fallback_reason"] = _classify_llm_fallback_reason(exc)
        logger.warning(
            "ai_draft_llm_fallback_local",
            exc_type=type(exc).__name__,
            error=str(exc),
        )
        return build_local_clinical_draft(question, gt), LOCAL_ENGINE
