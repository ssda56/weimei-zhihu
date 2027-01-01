"""Node 6: 5-Layer Deterministic Clinical Verifier (Verify-Before-Emit) & 6-State Status Router."""

from typing import Any

from app.core.logging import get_logger
from app.schemas.common import VerificationStatus
from app.services.ai.schemas import (
    DraftClaim,
    FailureCategory,
    StructuredClinicalDraft,
    TaskCheck,
    VerificationLayerDetail,
    VerificationResult,
)
from app.services.ai.verifier_citations import (
    check_layer2_citations,
    check_layer3_entailment,
    topics_align,
)
from app.services.ai.verifier_facts import (
    ClinicalGroundTruth,
    ResolvedFact,
    resolve_metric_fact,
)
from app.services.ai.verifier_numeric import (
    canonicalize_unit,
    check_layer1_numeric,
    extract_clinical_numeric_tokens,
    second_pass_l1_issues,
)
from app.services.ai.verifier_rendering import (
    STATUS_LABELS,
    build_restricted_factual_summary,
    claim_bullet,
    render_verified_markdown_from_claims,
)
from app.services.ai.verifier_scope import check_layer5_clinical_scope
from app.services.ai.verifier_sufficiency import check_layer4_sufficiency

logger = get_logger(__name__)

# Backward-compatible internal aliases preserved for existing callers and unit tests.
_ResolvedFact = ResolvedFact
_resolve_metric_fact = resolve_metric_fact
_canonicalize_unit = canonicalize_unit
_extract_clinical_numeric_tokens = extract_clinical_numeric_tokens
_second_pass_l1_issues = second_pass_l1_issues
_claim_bullet = claim_bullet
_check_layer1_numeric = check_layer1_numeric
_check_layer2_citations = check_layer2_citations
_check_layer3_entailment = check_layer3_entailment
_check_layer4_sufficiency = check_layer4_sufficiency
_check_layer5_clinical_scope = check_layer5_clinical_scope


def _failure_category_for_layers(
    layer1: VerificationLayerDetail,
    l2_fatal: bool,
    l3_fatal: bool,
    l5_fatal: bool,
) -> FailureCategory:
    if l5_fatal:
        return "CLINICAL_SCOPE"
    if l2_fatal or l3_fatal:
        return "CITATION_ERROR"
    message = layer1.message
    numeric_markers = (
        "数值冲突",
        "统计口径冲突",
        "统计口径表述冲突",
        "单位未在正文中唯一定位",
        "数值未在正文中唯一定位",
        "时间窗无效",
        "旧时间窗未完全修正",
        "模型版本冲突",
        "自动修正后二次核验未通过",
    )
    if any(marker in message for marker in numeric_markers):
        return "NUMERIC_BINDING"
    format_markers = (
        "claims 为空",
        "空白声明",
        "未在 metric_refs 中申报",
        "未在 metric_refs 登记",
        "未在已校验 claims.metric_refs 中登记",
        "缺少结构化 claims",
        "summary_md 为空",
    )
    if any(marker in message for marker in format_markers):
        return "FORMAT_ERROR"
    return "NUMERIC_BINDING"


def _verify_rendered_bullets_and_second_pass(
    verified_claims: list[DraftClaim],
    rendered_markdown: str,
    layer1: VerificationLayerDetail,
    gt: ClinicalGroundTruth,
) -> bool:
    """Run bullet integrity check and read-only L1 second pass; return True if L1 turns fatal."""
    if layer1.corrections:
        bullets = rendered_markdown.split("\n\n")
        for claim in verified_claims:
            bullet = _claim_bullet(claim)
            if bullet not in bullets:
                layer1.passed = False
                layer1.message = "修正后的论断与最终渲染正文不一致"
                layer1.corrections.clear()
                return True
            bullets.remove(bullet)

    final_issues = _second_pass_l1_issues(verified_claims, rendered_markdown, gt)
    if final_issues:
        layer1.passed = False
        layer1.message = "自动修正后二次核验未通过：" + "；".join(final_issues)
        layer1.corrections.clear()
        return True
    return False


def _build_failed_result(
    *,
    gt: ClinicalGroundTruth,
    layers: list[VerificationLayerDetail],
    category: FailureCategory,
    missing_items: list[str],
    include_missing: bool,
    task_checks: list[TaskCheck],
) -> VerificationResult:
    failed_reasons = [layer.message for layer in layers if not layer.passed]
    restricted_md = build_restricted_factual_summary(
        gt,
        reason="模型草稿未通过五层一致性门禁（" + "；".join(failed_reasons) + "），已安全降级。",
    )
    return VerificationResult(
        status=VerificationStatus.FAILED,
        label=STATUS_LABELS[VerificationStatus.FAILED],
        layers=layers,
        missing_data=missing_items if include_missing else [],
        verified_markdown=restricted_md,
        failure_category=category,
        summary_reason="；".join(failed_reasons),
        task_checks=task_checks,
    )


def _build_insufficient_result(
    *,
    gt: ClinicalGroundTruth,
    layers: list[VerificationLayerDetail],
    missing_items: list[str],
    task_checks: list[TaskCheck],
) -> VerificationResult:
    restricted_md = build_restricted_factual_summary(
        gt,
        reason="第 4 层数据充分性门禁拦截：请求任务缺少足够实测/测量数据支撑。",
        missing_data=missing_items,
    )
    return VerificationResult(
        status=VerificationStatus.INSUFFICIENT_EVIDENCE,
        label=STATUS_LABELS[VerificationStatus.INSUFFICIENT_EVIDENCE],
        layers=layers,
        missing_data=missing_items,
        verified_markdown=restricted_md,
        failure_category="INSUFFICIENT_DATA",
        summary_reason="数据不足：" + "；".join(missing_items),
        task_checks=task_checks,
    )


def _build_passed_or_partial_result(
    *,
    layers: list[VerificationLayerDetail],
    all_corrections: list[str],
    l4_partial: bool,
    missing_items: list[str],
    rendered_markdown: str,
    task_checks: list[TaskCheck],
) -> VerificationResult:
    if all_corrections:
        status = VerificationStatus.CORRECTED
    elif l4_partial:
        status = VerificationStatus.PARTIAL
    else:
        status = VerificationStatus.PASSED

    notes: list[str] = []
    if all_corrections:
        notes.append("> **校验自动修正记录**：" + "；".join(all_corrections) + "。")
    if l4_partial:
        notes.append(f"> **数据局限提示**：{layers[3].message}。")
    final_md = rendered_markdown + ("\n\n" + "\n\n".join(notes) if notes else "")

    if status == VerificationStatus.PARTIAL:
        summary_reason = "部分请求任务数据不足：" + "；".join(missing_items)
    elif status == VerificationStatus.CORRECTED:
        summary_reason = "已安全修正轻微偏差并通过二次核验：" + "；".join(all_corrections)
    else:
        summary_reason = "全部请求任务数据充分并通过五层校验"

    return VerificationResult(
        status=status,
        label=STATUS_LABELS[status],
        layers=layers,
        missing_data=missing_items if l4_partial else [],
        verified_markdown=final_md,
        summary_reason=summary_reason,
        task_checks=task_checks,
    )


def _build_l5_corpus(
    draft: StructuredClinicalDraft,
    verified_claims: list[DraftClaim],
    layer1: VerificationLayerDetail,
    rendered_markdown: str,
) -> str:
    parts = [
        draft.summary_md,
        *(c.statement for c in draft.claims),
        *(c.statement for c in verified_claims),
        *layer1.corrections,
    ]
    if rendered_markdown:
        parts.append(rendered_markdown)
    return "\n".join(parts)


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

        layer1, verified_claims, l1_fatal = _check_layer1_numeric(draft, gt)
        layer2, l2_fatal = _check_layer2_citations(verified_claims, draft.summary_md, gt)
        layer3, l3_fatal = _check_layer3_entailment(verified_claims, gt)
        cited_ids = {cid for claim in verified_claims for cid in claim.citation_ids}
        layer4, missing_items, l4_hard_insufficient, l4_partial, task_checks = (
            _check_layer4_sufficiency(gt, cited_ids)
        )

        can_render_claims = not (l4_hard_insufficient or l1_fatal or l2_fatal or l3_fatal) and bool(
            verified_claims
        )
        rendered_markdown = (
            render_verified_markdown_from_claims(verified_claims, gt) if can_render_claims else ""
        )
        if can_render_claims and _verify_rendered_bullets_and_second_pass(
            verified_claims, rendered_markdown, layer1, gt
        ):
            l1_fatal = True

        # Layer 5 inspects final rendered markdown (when eligible) AND raw summary/claim prose
        l5_corpus = _build_l5_corpus(draft, verified_claims, layer1, rendered_markdown)
        layer5, l5_fatal = _check_layer5_clinical_scope(l5_corpus, gt.role)

        layers = [layer1, layer2, layer3, layer4, layer5]
        if l1_fatal or l2_fatal or l3_fatal or l5_fatal:
            return _build_failed_result(
                gt=gt,
                layers=layers,
                category=_failure_category_for_layers(layer1, l2_fatal, l3_fatal, l5_fatal),
                missing_items=missing_items,
                include_missing=l4_hard_insufficient or l4_partial,
                task_checks=task_checks,
            )

        if l4_hard_insufficient:
            return _build_insufficient_result(
                gt=gt,
                layers=layers,
                missing_items=missing_items,
                task_checks=task_checks,
            )

        return _build_passed_or_partial_result(
            layers=layers,
            all_corrections=[*layer1.corrections, *layer2.corrections],
            l4_partial=l4_partial,
            missing_items=missing_items,
            rendered_markdown=rendered_markdown,
            task_checks=task_checks,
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
            failure_category="VERIFIER_ERROR",
            summary_reason="校验器内部异常，无法完成五层核验，未将内容标记为通过",
            task_checks=[],
        )


def serialize_verification_for_audit(result: VerificationResult) -> dict[str, Any]:
    """Serialize VerificationResult into a JSON-compatible dictionary."""
    return result.model_dump(mode="json")


__all__ = [
    "STATUS_LABELS",
    "ClinicalGroundTruth",
    "build_restricted_factual_summary",
    "render_verified_markdown_from_claims",
    "serialize_verification_for_audit",
    "topics_align",
    "verify_clinical_draft",
]
