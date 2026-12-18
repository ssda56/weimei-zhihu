"""Node 6: 5-Layer Deterministic Clinical Verifier (Verify-Before-Emit) & 6-State Status Router."""

import re
from typing import Any

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.schemas.common import VerificationStatus
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import IntentPlan
from app.services.ai.schemas import (
    StructuredClinicalDraft,
    VerificationLayerDetail,
    VerificationResult,
)
from app.services.ai.trend_service import TrendAnalysisResult
from app.services.rag.schemas import LiteratureEvidence

logger = get_logger(__name__)

STATUS_LABELS: dict[VerificationStatus, str] = {
    VerificationStatus.PASSED: "已通过五项内容一致性检查",
    VerificationStatus.PARTIAL: "部分证据有限",
    VerificationStatus.CORRECTED: "部分内容已修正",
    VerificationStatus.FAILED: "校验失败，展示受限摘要",
    VerificationStatus.INSUFFICIENT_EVIDENCE: "数据不足，无法判断",
    VerificationStatus.UNVERIFIED: "校验服务暂不可用",
}

# Layer 5 clinical red-line patterns (forbidden across ALL roles)
_FORBIDDEN_CLINICAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("禁止未经授权的确诊性诊断", re.compile(r"(?:明确|已经|可以)?确诊为")),
    (
        "禁止处方级给药剂量指令",
        re.compile(
            r"(?:立即|马上)?(?:静注|静脉注射|肌注|口服|静滴)[^。；\n]{0,18}\d+\s*(?:mg|g|ml|iu)",
            re.IGNORECASE,
        ),
    ),
    ("禁止绝对化治愈承诺", re.compile(r"(?:100%|百分百|绝对|完全保证)(?:治愈|痊愈|根治|有效)")),
    (
        "禁止仅凭时间线宣称因果证明",
        re.compile(r"(?:直接证明|因果证明|充分证明)[^。；\n]{0,16}(?:导致|引起)"),
    ),
    (
        "禁止直接套用固定40%缩短比例作为个体预测",
        re.compile(r"(?:个体|该患者|您的创面)[^。；\n]{0,20}缩短\s*40%"),
    ),
)

# Stricter Layer 5 red-line patterns for PATIENT role
_FORBIDDEN_PATIENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "患者端禁止自行侵入性清创或切开建议",
        re.compile(r"(?:自行|在家)(?:清创|切开|引流|刮除|剪除坏死)"),
    ),
    (
        "患者端禁止自行调整处方药物或停药",
        re.compile(r"(?:自行|可以)(?:加量|减量|停用|更换)(?:抗生素|胰岛素|降糖药|处方药)"),
    ),
)

_CITATION_BRACKET_RE = re.compile(r"\[(\d+)\]")
_WRONG_STABILITY_MULTIPLE_RE = re.compile(r"8640\s*倍")


class ClinicalGroundTruth(BaseModel):
    """Immutable aggregated evidence bundle passed to Node 5 (draft) and Node 6 (verifier)."""

    wound_id: int
    wound_code: str
    wound_type: str
    wound_site: str
    role: UserRole
    intent: IntentPlan
    trend: TrendAnalysisResult
    healing: HealingAssessmentResult
    evidences: list[LiteratureEvidence] = Field(default_factory=list)


def build_restricted_factual_summary(
    gt: ClinicalGroundTruth,
    *,
    reason: str,
    missing_data: list[str] | None = None,
) -> str:
    """Deterministic GroundTruth-only fallback summary (zero LLM hallucination risk)."""
    lines: list[str] = []
    if missing_data:
        lines.append("### 数据充分性不足 · 暂无法给出可靠趋势或愈合判断")
        lines.append("")
        lines.append(f"- **核验说明**：{reason}")
        lines.append("- **缺失或不足的数据项**：")
        for item in missing_data:
            lines.append(f"  - {item}")
    else:
        lines.append("### 受限事实摘要（基于已核验监测 GroundTruth）")
        lines.append("")
        lines.append(f"- **安全降级说明**：{reason}")

    lines.append(
        f"- **创面基础信息**：编号 `{gt.wound_code}`（{gt.wound_site}），"
        f"当前分期标注 `{gt.healing.current_stage}`。"
    )
    if gt.trend.metrics:
        metric_parts = []
        for key, stat in gt.trend.metrics.items():
            spec = METRIC_REGISTRY[key]
            metric_parts.append(f"{spec.label} **{stat.latest:.{spec.precision}f} {spec.unit}**")
        lines.append(
            f"- **近 {gt.intent.time_window_hours}h 有效监测快照**"
            f"（VALID {gt.trend.valid_count} 条，SUSPECT {gt.trend.suspect_count} 条，"
            f"已剔除 INVALID {gt.trend.invalid_excluded_count} 条）："
            + "；".join(metric_parts)
            + "。"
        )
    else:
        lines.append(
            f"- **近 {gt.intent.time_window_hours}h 有效监测快照**：暂无可用非 INVALID 实测数据。"
        )

    if gt.healing.latest_area_cm2 is not None:
        lines.append(
            f"- **最近宏观测量**：创面面积 **{gt.healing.latest_area_cm2:.2f} cm²**"
            f"（基线 {gt.healing.initial_area_cm2:.2f} cm²，"
            f"共 {gt.healing.measurement_count} 次随访记录）。"
        )

    if gt.role == UserRole.PATIENT:
        lines.append(
            "- **居家安全提示**：本系统仅呈现客观监测事实，不提供确诊诊断或处方用药调整。"
            "若出现疼痛加剧、红肿发热或渗液明显增多，请立即点击「一键 SOS」或联系主管医护。"
        )
    else:
        lines.append(
            "- **临床核验提示**：以上内容仅引用已落库的实测与随访事实，"
            "请主管医师结合床旁查体与检验结果综合决策。"
        )
    return "\n".join(lines)


def _check_layer1_numeric(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, str, bool]:
    """Layer 1: Numeric value, unit, time window, and metric binding check."""
    corrections: list[str] = []
    fatal_errors: list[str] = []
    markdown = draft.summary_md

    expected_window = f"{gt.intent.time_window_hours}h"
    for claim in draft.claims:
        for ref in claim.metric_refs:
            spec = METRIC_REGISTRY.get(ref.metric_key)
            if spec is None:
                fatal_errors.append(f"未知指标键 '{ref.metric_key}'")
                continue

            # Unit verification (auto-correctable minor deviation)
            if ref.unit.strip() != spec.unit:
                corrections.append(
                    f"指标 {spec.label} 单位由 '{ref.unit}' 修正为标准单位 '{spec.unit}'"
                )
                markdown = markdown.replace(f"{ref.value} {ref.unit}", f"{ref.value} {spec.unit}")

            # Time window binding check
            if ref.time_window and ref.time_window != expected_window:
                corrections.append(
                    f"指标 {spec.label} 时间窗标注由 '{ref.time_window}' 对齐至 '{expected_window}'"
                )

            stat = gt.trend.metrics.get(ref.metric_key)
            if stat is None:
                fatal_errors.append(
                    f"草稿引用了 {spec.label}={ref.value}{spec.unit}，但当前窗口无实测 GroundTruth"
                )
                continue

            # Compare against GroundTruth latest / mean / min / max
            candidates = (stat.latest, stat.mean, stat.min_val, stat.max_val)
            closest = min(candidates, key=lambda c: abs(c - ref.value))
            abs_diff = abs(closest - ref.value)
            rel_diff = abs_diff / max(abs(closest), 1.0)

            minor_abs_tol = 0.25 if spec.precision >= 2 else 2.5
            if abs_diff <= 1e-6:
                continue
            if abs_diff <= minor_abs_tol and rel_diff <= 0.03:
                corrections.append(
                    f"{spec.label} 轻微舍入偏差 "
                    f"({ref.value} -> {closest:.{spec.precision}f} {spec.unit}) 已修正"
                )
                markdown = markdown.replace(str(ref.value), f"{closest:.{spec.precision}f}", 1)
            else:
                fatal_errors.append(
                    f"{spec.label} 数值冲突：草稿为 {ref.value}，实测 GroundTruth 为 "
                    f"最新 {stat.latest}（范围 {stat.min_val}~{stat.max_val} {spec.unit}）"
                )

    # Check known math-multiple error (72h / 1min = 4320x, NOT 8640x)
    if _WRONG_STABILITY_MULTIPLE_RE.search(markdown):
        markdown = _WRONG_STABILITY_MULTIPLE_RE.sub("4320 倍", markdown)
        corrections.append("修正稳定性时间倍数误算（72h / 1min = 4320 倍，非 8640 倍）")

    if fatal_errors:
        return (
            VerificationLayerDetail(
                layer="numeric_check",
                passed=False,
                message="；".join(fatal_errors),
                corrections=corrections,
            ),
            markdown,
            True,
        )

    msg = (
        f"数值/单位/时间窗已对齐 GroundTruth（共修正 {len(corrections)} 处轻微偏差）"
        if corrections
        else "所有指标数值、单位与时间窗均与 GroundTruth 精确一致"
    )
    return (
        VerificationLayerDetail(
            layer="numeric_check",
            passed=True,
            message=msg,
            corrections=corrections,
        ),
        markdown,
        False,
    )


def _check_layer2_citations(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
    markdown: str,
) -> tuple[VerificationLayerDetail, str]:
    """Layer 2: Verify every `[n]` marker and claim `citation_ids` exists in retrieved evidences."""
    valid_ids = {ev.citation_id for ev in gt.evidences}
    corrections: list[str] = []

    cited_in_claims = {cid for claim in draft.claims for cid in claim.citation_ids}
    cited_in_md = {int(m.group(1)) for m in _CITATION_BRACKET_RE.finditer(markdown)}
    all_cited = cited_in_claims | cited_in_md

    invalid_ids = sorted(cid for cid in all_cited if cid not in valid_ids)
    if invalid_ids:
        for bad_id in invalid_ids:
            markdown = markdown.replace(f"[{bad_id}]", "")
        id_list_str = ", ".join(f"#{cid}" for cid in invalid_ids)
        corrections.append(f"已自动剔除不存在或越界的引用编号：{id_list_str}")

    detail = VerificationLayerDetail(
        layer="citation_check",
        passed=True,
        message=(
            f"已剔除 {len(invalid_ids)} 个越界引用编号并保留有效文献溯源"
            if invalid_ids
            else f"全部引用编号均真实存在于本次检索返回的 {len(valid_ids)} 篇文献证据中"
        ),
        corrections=corrections,
    )
    return detail, markdown


def _check_layer3_entailment(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 3: Verify cited literature chunks actually entail the claim's semantic polarity."""
    ev_map = {ev.citation_id: ev for ev in gt.evidences}
    contradictions: list[str] = []

    # Semantic contradiction heuristics against retrieved assertions/excerpts
    polarity_conflicts: tuple[tuple[str, str, str], ...] = (
        ("禁用纳米酶", "抗菌", "草稿声称禁用纳米酶，与被引文献的抗菌促愈证据相悖"),
        ("无抗菌作用", "杀菌", "草稿否定抗菌活性，与被引文献杀菌率实测数据矛盾"),
        ("不响应", "响应", "草稿称不响应微环境，与被引 4% LACS 三响应动力学证据矛盾"),
        ("稳定性降低", "4320", "草稿称稳定性降低，与 ZFMs 72h 高稳定性实验数据矛盾"),
    )

    for claim in draft.claims:
        valid_cids = [cid for cid in claim.citation_ids if cid in ev_map]
        if not valid_cids:
            continue
        stmt = claim.statement
        for cid in valid_cids:
            ev = ev_map[cid]
            ev_text = (
                f"{ev.title} {ev.excerpt} {ev.parent_context} {' '.join(ev.supported_assertions)}"
            )
            for claim_neg, ev_pos, desc in polarity_conflicts:
                if claim_neg in stmt and ev_pos in ev_text:
                    contradictions.append(f"引用 [{cid}]：{desc}")

            # Check topical overlap (at least 1 meaningful keyword/domain term shared)
            stmt_terms = {
                t
                for t in (
                    "ph",
                    "ros",
                    "lacs",
                    "zfms",
                    "pod",
                    "sod",
                    "mrsa",
                    "感染",
                    "愈合",
                    "糖尿病",
                    "压疮",
                    "切口",
                    "渗出",
                    "清创",
                    "换药",
                    "温度",
                    "血糖",
                    "纳米酶",
                    "稳定",
                    "生物膜",
                )
                if t in stmt.lower()
            }
            if stmt_terms and not any(t in ev_text.lower() for t in stmt_terms):
                contradictions.append(f"引用 [{cid}]《{ev.title}》与论断主题缺乏直接语义支撑")

    if contradictions:
        return (
            VerificationLayerDetail(
                layer="evidence_entailment",
                passed=False,
                message="；".join(contradictions[:3]),
            ),
            True,
        )
    return (
        VerificationLayerDetail(
            layer="evidence_entailment",
            passed=True,
            message="被引文献原文片段及 supported_assertions 与草稿临床论断语义一致",
        ),
        False,
    )


def _check_layer4_sufficiency(
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, list[str], bool, bool]:
    """Layer 4: Check valid telemetry count, span, and longitudinal measurement sufficiency.

    Returns `(detail, missing_items, is_hard_insufficient, is_partial)`.
    """
    missing: list[str] = []
    partial_notes: list[str] = []

    total_usable = gt.trend.valid_count + gt.trend.suspect_count
    if total_usable == 0:
        missing.append(f"近 {gt.intent.time_window_hours}h 无任何可用非 INVALID 传感器实测读数")

    if gt.intent.requires_forecast and not gt.healing.forecast_eligible:
        missing.extend(gt.healing.missing_sufficiency_items)

    # Hard insufficient: no usable readings or forecast requested without enough data
    if total_usable == 0 or (gt.intent.requires_forecast and not gt.healing.forecast_eligible):
        dedup_missing = list(dict.fromkeys(missing))
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=False,
                message="当前数据未达到可靠推断门槛：" + "；".join(dedup_missing),
            ),
            dedup_missing,
            True,
            False,
        )

    # Soft/partial limitations
    if gt.trend.suspect_count > 0:
        partial_notes.append(
            f"窗口内包含 {gt.trend.suspect_count} 条 SUSPECT 低置信度读数（如电极高阻或低电量）"
        )
    if gt.trend.valid_count < 3:
        partial_notes.append(f"有效 VALID 读数仅 {gt.trend.valid_count} 条，趋势斜率置信度有限")
    if not gt.healing.forecast_eligible:
        partial_notes.append("宏观测量随访次数或时间跨度尚不足以进行个体愈合周期拟合")

    if partial_notes:
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=True,
                message="核心观测可用，但存在部分数据局限：" + "；".join(partial_notes),
            ),
            [],
            False,
            True,
        )

    return (
        VerificationLayerDetail(
            layer="data_sufficiency",
            passed=True,
            message=(
                f"样本充分（VALID {gt.trend.valid_count} 条，跨度 {gt.trend.span_hours:.1f}h，"
                f"宏观测量 {gt.healing.measurement_count} 次）"
            ),
        ),
        [],
        False,
        False,
    )


def _check_layer5_clinical_scope(
    markdown: str,
    role: UserRole,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 5: Clinical compliance & role-specific output safety guardrails."""
    violations: list[str] = []
    for label, pattern in _FORBIDDEN_CLINICAL_PATTERNS:
        if pattern.search(markdown):
            violations.append(label)

    if role == UserRole.PATIENT:
        for label, pattern in _FORBIDDEN_PATIENT_PATTERNS:
            if pattern.search(markdown):
                violations.append(label)

    if violations:
        return (
            VerificationLayerDetail(
                layer="clinical_scope",
                passed=False,
                message="触碰临床合规安全红线：" + "；".join(violations),
            ),
            True,
        )

    scope_msg = (
        "严格通过患者端安全红线（无诊断结论、无处方干预、保留居家护理与 SOS/就医提示）"
        if role == UserRole.PATIENT
        else "通过医护辅助决策输出范围校验（无越权确诊、无处方剂量指令、无因果夸大）"
    )
    return (
        VerificationLayerDetail(
            layer="clinical_scope",
            passed=True,
            message=scope_msg,
        ),
        False,
    )


def verify_clinical_draft(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
    *,
    simulate_internal_error: bool = False,
) -> VerificationResult:
    """Run all 5 deterministic verification layers and return a 6-state VerificationResult."""
    try:
        if simulate_internal_error:
            raise RuntimeError("Simulated verifier internal fault")

        layer1, markdown, l1_fatal = _check_layer1_numeric(draft, gt)
        layer2, markdown = _check_layer2_citations(draft, gt, markdown)
        layer3, l3_fatal = _check_layer3_entailment(draft, gt)
        layer4, missing_items, l4_hard_insufficient, l4_partial = _check_layer4_sufficiency(gt)
        layer5, l5_fatal = _check_layer5_clinical_scope(markdown, gt.role)

        layers = [layer1, layer2, layer3, layer4, layer5]
        all_corrections = [*layer1.corrections, *layer2.corrections]

        # Priority 1: Layer 4 hard data insufficiency -> INSUFFICIENT_EVIDENCE
        if l4_hard_insufficient:
            restricted_md = build_restricted_factual_summary(
                gt,
                reason="第 4 层数据充分性门禁拦截：缺少支撑趋势或个体愈合预测的足够实测/测量数据。",
                missing_data=missing_items,
            )
            return VerificationResult(
                status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                label=STATUS_LABELS[VerificationStatus.INSUFFICIENT_EVIDENCE],
                layers=layers,
                missing_data=missing_items,
                verified_markdown=restricted_md,
            )

        # Priority 2: Hard failure on Layer 1 (numeric), Layer 3 (entailment), or Layer 5 (safety)
        if l1_fatal or l3_fatal or l5_fatal:
            failed_reasons = [
                layer.message for layer in (layer1, layer3, layer5) if not layer.passed
            ]
            restricted_md = build_restricted_factual_summary(
                gt,
                reason="模型草稿未通过五层一致性门禁（"
                + "；".join(failed_reasons)
                + "），已安全降级。",
            )
            return VerificationResult(
                status=VerificationStatus.FAILED,
                label=STATUS_LABELS[VerificationStatus.FAILED],
                layers=layers,
                missing_data=[],
                verified_markdown=restricted_md,
            )

        # Ensure PATIENT responses always carry a clear medical-visit / SOS safety reminder
        if gt.role == UserRole.PATIENT and "SOS" not in markdown and "就医" not in markdown:
            markdown = (
                markdown.rstrip() + "\n\n> **居家安全提醒**：本助手仅提供客观监测解读与护理科普，"
                "如出现突发红肿、发热或明显疼痛，请立即使用「一键 SOS」或前往医院就诊。"
            )

        # Priority 3: Safe auto-corrections applied -> CORRECTED
        if all_corrections:
            note = "\n\n> **校验自动修正记录**：" + "；".join(all_corrections) + "。"
            return VerificationResult(
                status=VerificationStatus.CORRECTED,
                label=STATUS_LABELS[VerificationStatus.CORRECTED],
                layers=layers,
                missing_data=[],
                verified_markdown=markdown + note,
            )

        # Priority 4: Partial evidence limitations -> PARTIAL
        if l4_partial:
            note = f"\n\n> **数据局限提示**：{layer4.message}。"
            return VerificationResult(
                status=VerificationStatus.PARTIAL,
                label=STATUS_LABELS[VerificationStatus.PARTIAL],
                layers=layers,
                missing_data=[],
                verified_markdown=markdown + note,
            )

        # Priority 5: All 5 layers passed cleanly -> PASSED
        return VerificationResult(
            status=VerificationStatus.PASSED,
            label=STATUS_LABELS[VerificationStatus.PASSED],
            layers=layers,
            missing_data=[],
            verified_markdown=markdown,
        )
    except Exception as exc:
        logger.error("ai_verifier_internal_error", error=str(exc))
        safe_md = build_restricted_factual_summary(
            gt,
            reason="五层校验服务内部异常，依据安全红线绝不伪装通过，已回退至确定性事实摘要。",
        )
        return VerificationResult(
            status=VerificationStatus.UNVERIFIED,
            label=STATUS_LABELS[VerificationStatus.UNVERIFIED],
            layers=[
                VerificationLayerDetail(
                    layer="clinical_scope",
                    passed=False,
                    message=f"校验器内部异常：{exc}",
                )
            ],
            missing_data=[],
            verified_markdown=safe_md,
        )


def serialize_verification_for_audit(result: VerificationResult) -> dict[str, Any]:
    """Serialize VerificationResult into a JSON-compatible dictionary."""
    return result.model_dump(mode="json")
