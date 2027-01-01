"""Deterministic verified Markdown rendering and GroundTruth-only fallback summaries."""

from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.schemas.common import VerificationStatus
from app.services.ai.schemas import DraftClaim
from app.services.ai.verifier_facts import ClinicalGroundTruth

STATUS_LABELS: dict[VerificationStatus, str] = {
    VerificationStatus.PASSED: "已通过五项内容一致性检查",
    VerificationStatus.PARTIAL: "部分证据有限",
    VerificationStatus.CORRECTED: "部分内容已修正",
    VerificationStatus.FAILED: "校验失败，展示受限摘要",
    VerificationStatus.INSUFFICIENT_EVIDENCE: "数据不足，无法判断",
    VerificationStatus.UNVERIFIED: "校验服务暂不可用",
}

_DATA_CONTEXT_LABELS: dict[str, str] = {
    "CLINICAL": "真实硬件/医护临床实测上下文",
    "DEMO_SIMULATION": "仿真演示上下文（非真实硬件采集，仅用于演示与教学）",
    "EMPTY": "受控监测数据上下文",
}

_CLAIM_SECTION_ORDER: tuple[tuple[str, str], ...] = (
    ("OBSERVATION", "微环境与监测观测"),
    ("TREND", "趋势与护理干预时间关联"),
    ("FORECAST", "动力学推演与愈合随访评估"),
    ("CARE_ADVICE", "循证护理与临床辅助建议"),
)


def claim_bullet(claim: DraftClaim) -> str:
    """Render one verified claim as a bullet item, appending any missing `[n]` markers."""
    stmt = claim.statement.strip()
    missing_cites = [cid for cid in dict.fromkeys(claim.citation_ids) if f"[{cid}]" not in stmt]
    if missing_cites:
        suffix = "".join(f"[{cid}]" for cid in missing_cites)
        if stmt.endswith(("。", "！", "？")):
            stmt = f"{stmt[:-1]}{suffix}{stmt[-1]}"
        else:
            stmt = f"{stmt}{suffix}"
    return f"- {stmt}"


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


def render_verified_markdown_from_claims(
    verified_claims: list[DraftClaim],
    gt: ClinicalGroundTruth,
) -> str:
    """Deterministically assemble final user-facing markdown strictly from verified claims."""
    lines: list[str] = []
    if gt.role == UserRole.PATIENT:
        lines.append(f"### 居家创面护理客观解读（创面 `{gt.wound_code}` · {gt.wound_site}）")
    else:
        lines.append(
            f"### {gt.wound_site}（`{gt.wound_code}`）"
            f"近 {gt.intent.time_window_hours}h 临床辅助分析"
        )

    effective_mode = (
        gt.trend.context_mode if gt.trend.context_mode != "EMPTY" else gt.healing.context_mode
    )
    context_label = _DATA_CONTEXT_LABELS.get(effective_mode, _DATA_CONTEXT_LABELS["EMPTY"])
    lines.append(
        f"> **数据来源模式**：{context_label}（当前创面分期 `{gt.healing.current_stage}`，"
        f"动力学模型 `{gt.healing.model_version}`）。"
    )

    grouped: dict[str, list[DraftClaim]] = {ctype: [] for ctype, _ in _CLAIM_SECTION_ORDER}
    for claim in verified_claims:
        grouped.setdefault(claim.claim_type, []).append(claim)

    section_idx = 0
    for ctype, title in _CLAIM_SECTION_ORDER:
        items = grouped.get(ctype)
        if not items:
            continue
        section_idx += 1
        lines.append(f"#### {section_idx}. {title}")
        for claim in items:
            lines.append(claim_bullet(claim))

    if gt.role == UserRole.PATIENT:
        lines.append(
            "> **居家安全提醒**：本助手仅提供客观监测解读与护理科普，不提供确诊诊断或处方药物调整。"
            "如出现突发红肿、发热、渗液明显增多或明显疼痛，请立即使用「一键 SOS」或前往医院就诊。"
        )
    else:
        lines.append(
            "> **临床核验提示**：以上内容由已通过五层校验的结构化论断确定性组装，"
            "仅作临床辅助参考，请主管医师结合床旁查体与实验室检验综合决策。"
        )
    return "\n\n".join(lines)
