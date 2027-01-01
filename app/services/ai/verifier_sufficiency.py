"""Layer 4: Task-aware 8-dimension data sufficiency gate with quantified limitations."""

from app.services.ai.schemas import TaskCheck, VerificationLayerDetail
from app.services.ai.sufficiency import (
    TASK_LABELS,
    WoundReadiness,
    evaluate_wound_readiness,
    legacy_requested_tasks,
)
from app.services.ai.verifier_facts import ClinicalGroundTruth

_SCOPE_LIMITATIONS: tuple[tuple[str, str], ...] = (
    (
        "ABSTRACT_ONLY",
        "仅摘要入库，证据范围仅限摘要，不包含全文方法学与完整统计数据，请结合原文核验",
    ),
    ("METADATA_ONLY", "仅元数据入库，仅供题录定位，不能作为临床结论依据"),
)


def _requested_task_keys(gt: ClinicalGroundTruth) -> list[str]:
    requested = list(
        dict.fromkeys(task for task in (gt.intent.requested_tasks or []) if task in TASK_LABELS)
    )
    if requested:
        return requested
    return [task for task in legacy_requested_tasks(gt.intent) if task in TASK_LABELS]


def _layer4_task_checks(
    gt: ClinicalGroundTruth,
    readiness: WoundReadiness | None = None,
) -> list[TaskCheck]:
    readiness = readiness or evaluate_wound_readiness(gt.trend, gt.healing, gt.evidences)
    by_key = {check.task_key: check for check in readiness.task_checks}
    return [by_key[key] for key in _requested_task_keys(gt) if key in by_key]


def _insufficient_layer4_result(
    missing: list[str],
    checks: list[TaskCheck],
) -> tuple[VerificationLayerDetail, list[str], bool, bool, list[TaskCheck]]:
    deduped = list(dict.fromkeys(missing))
    return (
        VerificationLayerDetail(
            layer="data_sufficiency",
            passed=False,
            message="当前数据未达到可靠推断门槛：" + "；".join(deduped),
        ),
        deduped,
        True,
        False,
        checks,
    )


def _collect_partial_notes(
    gt: ClinicalGroundTruth,
    limited_or_insufficient: list[TaskCheck],
    cited: set[int] | None,
) -> list[str]:
    """Collect quantified partial-evidence notes for Layer 4."""
    partial_notes = [f"{c.label}（{c.status}）：{c.detail}" for c in limited_or_insufficient]
    if gt.trend.suspect_count > 0:
        partial_notes.append(
            f"窗口内包含 {gt.trend.suspect_count} 条 SUSPECT 低置信度读数（如电极高阻或低电量）"
        )
    if gt.trend.valid_count < 3:
        partial_notes.append(f"有效 VALID 读数仅 {gt.trend.valid_count} 条，趋势斜率置信度有限")
    if not gt.healing.forecast_eligible:
        partial_notes.append("宏观测量随访次数或时间跨度尚不足以进行个体愈合周期拟合")

    cited_ids = cited or set()
    for scope, limitation in _SCOPE_LIMITATIONS:
        markers = "、".join(
            f"[{ev.citation_id}]"
            for ev in gt.evidences
            if ev.content_scope == scope and ev.citation_id in cited_ids
        )
        if markers:
            partial_notes.append(f"文献 {markers} 为{limitation}")
    return partial_notes


def _hard_insufficiency_missing(
    gt: ClinicalGroundTruth,
    checks: list[TaskCheck],
    missing: list[str],
) -> list[str] | None:
    """Return blocking missing-data reasons if Layer 4 must reject as INSUFFICIENT_EVIDENCE."""
    total_usable = gt.trend.valid_count + gt.trend.suspect_count
    if total_usable == 0:
        return [*missing, f"近 {gt.intent.time_window_hours}h 无任何可用非 INVALID 传感器实测读数"]

    # New task-aware requests require at least one clinically READY requested task
    # (literature alone is not patient evidence); otherwise block as INSUFFICIENT_EVIDENCE.
    core_checks = [c for c in checks if c.task_key != "literature_assist"]
    if (
        gt.intent.requested_tasks
        and core_checks
        and not any(c.status == "READY" for c in core_checks)
    ):
        return missing or ["所请求的分析任务缺少足够实测/测量数据"]

    # Legacy callers without explicit requested_tasks keep the prior LIMITED semantics:
    # if every task is hard INSUFFICIENT (no READY and no LIMITED), block the output.
    if not any(c.status in {"READY", "LIMITED"} for c in checks):
        return missing or ["所请求的分析任务缺少足够实测/测量数据"]
    return None


def check_layer4_sufficiency(
    gt: ClinicalGroundTruth,
    cited: set[int] | None = None,
) -> tuple[VerificationLayerDetail, list[str], bool, bool, list[TaskCheck]]:
    """Layer 4: task-aware 8-dimension data sufficiency with quantified limitations."""
    readiness = evaluate_wound_readiness(gt.trend, gt.healing, gt.evidences)
    checks = _layer4_task_checks(gt, readiness)
    limited_or_insufficient = [c for c in checks if c.status != "READY"]
    missing = list(dict.fromkeys(c.detail for c in limited_or_insufficient))

    hard_missing = _hard_insufficiency_missing(gt, checks, missing)
    if hard_missing is not None:
        return _insufficient_layer4_result(hard_missing, checks)

    partial_notes = _collect_partial_notes(gt, limited_or_insufficient, cited)
    if partial_notes:
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=True,
                message="核心观测可用，但存在部分数据局限：" + "；".join(partial_notes),
            ),
            missing,
            False,
            True,
            checks,
        )

    return (
        VerificationLayerDetail(
            layer="data_sufficiency",
            passed=True,
            message=(
                f"样本充分（VALID {gt.trend.valid_count} 条，跨度 {gt.trend.span_hours:.1f}h，"
                f"宏观测量 {gt.healing.measurement_count} 次；请求任务 "
                f"{', '.join(c.task_key for c in checks)} 全部就绪）"
            ),
        ),
        [],
        False,
        False,
        checks,
    )
