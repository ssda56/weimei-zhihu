"""Phase 21 shared 8-task data-sufficiency engine for demo readiness and L4 verification."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.schemas import TaskCheck
from app.services.ai.trend_service import TrendAnalysisResult
from app.services.rag.schemas import LiteratureEvidence

TaskStatus = Literal["READY", "LIMITED", "INSUFFICIENT"]
ReadinessStatus = Literal["READY", "PARTIAL", "INSUFFICIENT"]

TASK_LABELS: dict[str, str] = {
    "microenv_interpretation": "微环境综合解读",
    "infection_trend": "感染风险趋势评估",
    "area_change": "创面面积变化评估",
    "healing_forecast": "个体愈合周期预测",
    "lacs_release": "LACS 释药状态评估",
    "zfms_activity": "ZFMs 双酶活性评估",
    "intervention_association": "护理干预时间关联",
    "literature_assist": "文献循证支持",
}
TASK_KEYS: tuple[str, ...] = tuple(TASK_LABELS)
DEMO_INIT_NOTES_PREFIX = "[模拟测试初始化]"

REQUIRED_24H_VALID_COUNT = 3
REQUIRED_MEASUREMENT_COUNT = 2
REQUIRED_MEASUREMENT_SPAN_HOURS = 24.0

_READINESS_LABELS: dict[str, str] = {
    "READY": "已就绪",
    "PARTIAL": "部分就绪",
    "LIMITED": "部分就绪",
    "INSUFFICIENT": "数据不足",
}


class WoundReadiness(BaseModel):
    """Canonical demo readiness summary derived from all eight task gates."""

    status: ReadinessStatus
    label: str
    recent_24h_valid_count: int
    required_24h_valid_count: int = REQUIRED_24H_VALID_COUNT
    latest_valid_reading_at: datetime | None
    measurement_count: int
    required_measurement_count: int = REQUIRED_MEASUREMENT_COUNT
    measurement_span_hours: float
    required_measurement_span_hours: float = REQUIRED_MEASUREMENT_SPAN_HOURS
    kinetics_available: bool
    forecast_eligible: bool
    forecast_status: str
    missing_items: list[str] = Field(default_factory=list)
    supported_tasks: list[str] = Field(default_factory=list)
    limited_tasks: list[str] = Field(default_factory=list)
    task_checks: list[TaskCheck] = Field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def as_ai_readiness(self) -> dict[str, Any]:
        """The exact DemoItem.ai_readiness wire contract (without internal task checks)."""
        data = self.model_dump(mode="json", exclude={"task_checks"})
        return data


def _task(
    key: str,
    status: TaskStatus,
    detail: str,
) -> TaskCheck:
    return TaskCheck(task_key=key, label=TASK_LABELS[key], status=status, detail=detail)


def _valid_telemetry_gate(trend: TrendAnalysisResult) -> tuple[bool, str]:
    recent = int(trend.recent_24h_valid_count)
    valid = int(trend.valid_count)
    if valid == 0:
        return False, "窗口内无有效 VALID 传感器读数"
    if recent < REQUIRED_24H_VALID_COUNT:
        return False, (
            f"近24h有效读数 {recent}/{REQUIRED_24H_VALID_COUNT} 条，"
            f"缺少 {REQUIRED_24H_VALID_COUNT - recent} 条"
        )
    if valid < REQUIRED_24H_VALID_COUNT:
        return False, (
            f"窗口有效读数 {valid}/{REQUIRED_24H_VALID_COUNT} 条，"
            f"缺少 {REQUIRED_24H_VALID_COUNT - valid} 条"
        )
    return True, f"近24h有效 VALID 读数 {recent} 条，窗口有效读数 {valid} 条"


def evaluate_wound_readiness(
    trend: TrendAnalysisResult,
    healing: HealingAssessmentResult,
    evidences: list[LiteratureEvidence],
) -> WoundReadiness:
    """Evaluate the 8 analysis tasks independently and return a quantified readiness result."""
    checks: list[TaskCheck] = []
    telemetry_ok, telemetry_detail = _valid_telemetry_gate(trend)

    if not trend.metrics or trend.valid_count == 0:
        microenv_status: TaskStatus = "INSUFFICIENT"
    elif telemetry_ok:
        microenv_status = "READY"
    else:
        microenv_status = "LIMITED"
    checks.append(_task("microenv_interpretation", microenv_status, telemetry_detail))

    infection_metrics = [k for k in ("ph", "ros", "glucose", "temp") if k in trend.metrics]
    if not infection_metrics:
        checks.append(
            _task(
                "infection_trend",
                "INSUFFICIENT",
                "缺少 pH/ROS/葡萄糖/温度感染相关指标，无法评估感染趋势",
            )
        )
    elif not telemetry_ok:
        checks.append(_task("infection_trend", "LIMITED", telemetry_detail))
    else:
        checks.append(
            _task(
                "infection_trend",
                "READY",
                f"可用感染相关指标 {len(infection_metrics)} 项；{telemetry_detail}",
            )
        )

    if healing.latest_area_cm2 is None or healing.measurement_count == 0:
        checks.append(_task("area_change", "INSUFFICIENT", "缺创面宏观测量随访，无法计算面积变化"))
    elif (
        healing.measurement_count < REQUIRED_MEASUREMENT_COUNT
        or healing.measurement_span_hours < REQUIRED_MEASUREMENT_SPAN_HOURS
    ):
        checks.append(
            _task(
                "area_change",
                "LIMITED",
                f"创面测量随访 {healing.measurement_count}/{REQUIRED_MEASUREMENT_COUNT} 次，"
                f"跨度 {healing.measurement_span_hours:.1f}/"
                f"{REQUIRED_MEASUREMENT_SPAN_HOURS:.0f} 小时，"
                "面积变化纵向证据尚有限",
            )
        )
    else:
        checks.append(
            _task(
                "area_change",
                "READY",
                f"创面测量随访 {healing.measurement_count} 次，"
                f"跨度 {healing.measurement_span_hours:.1f} 小时，最近面积 "
                f"{healing.latest_area_cm2:.2f} cm²",
            )
        )

    if not healing.forecast_eligible:
        reasons = "；".join(healing.missing_sufficiency_items) or "愈合预测条件未满足"
        checks.append(_task("healing_forecast", "INSUFFICIENT", reasons))
    elif (
        healing.measurement_count < REQUIRED_MEASUREMENT_COUNT
        or healing.measurement_span_hours < REQUIRED_MEASUREMENT_SPAN_HOURS
        or trend.recent_24h_valid_count < REQUIRED_24H_VALID_COUNT
    ):
        checks.append(
            _task(
                "healing_forecast",
                "LIMITED",
                f"随访 {healing.measurement_count}/{REQUIRED_MEASUREMENT_COUNT} 次，"
                f"跨度 {healing.measurement_span_hours:.1f}/"
                f"{REQUIRED_MEASUREMENT_SPAN_HOURS:.0f} 小时，"
                f"近24h有效读数 {trend.recent_24h_valid_count}/{REQUIRED_24H_VALID_COUNT}",
            )
        )
    elif healing.forecast_status != "ELIGIBLE" or healing.predicted_healing_days is None:
        checks.append(
            _task(
                "healing_forecast",
                "LIMITED",
                f"预测状态为 {healing.forecast_status}，未产生个体愈合周期估计",
            )
        )
    else:
        checks.append(
            _task(
                "healing_forecast",
                "READY",
                f"预测状态 ELIGIBLE，预计 {healing.predicted_healing_days:.1f} 天，"
                f"随访 {healing.measurement_count} 次，"
                f"跨度 {healing.measurement_span_hours:.1f} 小时",
            )
        )

    if healing.latest_lacs_release_rate_pct is None:
        checks.append(
            _task(
                "lacs_release",
                "INSUFFICIENT",
                "无有效动力学推演记录，无法评估 LACS 瞬时/累计释药",
            )
        )
    elif not telemetry_ok:
        checks.append(
            _task(
                "lacs_release",
                "INSUFFICIENT",
                "近期有效读数不足，既有动力学推演不能视为当前有效释药依据",
            )
        )
    elif healing.cumulative_lacs_release_pct <= 0.0:
        checks.append(
            _task(
                "lacs_release",
                "LIMITED",
                f"有瞬时释药速率 {healing.latest_lacs_release_rate_pct:.1f}%，但累计释药量尚未形成",
            )
        )
    else:
        checks.append(
            _task(
                "lacs_release",
                "READY",
                f"瞬时释药速率 {healing.latest_lacs_release_rate_pct:.1f}%，"
                f"累计释药 {healing.cumulative_lacs_release_pct:.2f}%",
            )
        )

    has_pod = healing.latest_zfms_pod_activity is not None
    has_sod = healing.latest_zfms_sod_activity is not None
    if not telemetry_ok:
        checks.append(
            _task(
                "zfms_activity",
                "INSUFFICIENT",
                "近期有效读数不足，无法确认当前 ZFMs POD/SOD 双酶活性",
            )
        )
    elif has_pod and has_sod:
        checks.append(
            _task(
                "zfms_activity",
                "READY",
                f"POD {healing.latest_zfms_pod_activity:.1f}% / "
                f"SOD {healing.latest_zfms_sod_activity:.1f}% 均可用",
            )
        )
    elif has_pod or has_sod:
        checks.append(
            _task(
                "zfms_activity",
                "LIMITED",
                "ZFMs 双酶活性仅有一项可用，缺少 " + ("SOD" if has_pod else "POD"),
            )
        )
    else:
        checks.append(_task("zfms_activity", "INSUFFICIENT", "无 ZFMs POD/SOD 双酶活性动力学记录"))

    associations = [
        a
        for a in trend.temporal_associations
        if a.pre_count > 0 and a.post_count > 0 and a.metric_deltas
    ]
    if associations:
        checks.append(
            _task(
                "intervention_association",
                "READY",
                f"可用护理干预前后时间关联 {len(associations)} 条（仅时间关联，非因果证明）",
            )
        )
    elif trend.temporal_associations:
        checks.append(
            _task(
                "intervention_association",
                "LIMITED",
                "护理事件前后有效读数不足，尚无完整的时间关联量化",
            )
        )
    else:
        checks.append(
            _task(
                "intervention_association",
                "INSUFFICIENT",
                "窗口内无护理事件前后有效读数配对，无法量化干预时间关联",
            )
        )

    usable_lit = [
        ev
        for ev in evidences
        if ev.content_scope != "METADATA_ONLY" and (ev.excerpt.strip() or ev.parent_context.strip())
    ]
    if usable_lit:
        checks.append(
            _task(
                "literature_assist",
                "READY",
                f"可用循证文献 {len(usable_lit)} 条，最高证据级别 {usable_lit[0].evidence_level}",
            )
        )
    elif evidences:
        checks.append(
            _task(
                "literature_assist",
                "LIMITED",
                f"仅检索到 {len(evidences)} 条元数据文献，缺少可引用的摘要/全文证据",
            )
        )
    else:
        checks.append(_task("literature_assist", "INSUFFICIENT", "当前知识库未检索到可用文献证据"))

    # Public readiness task lists use reader-facing Chinese labels; the structured
    # task_checks retain stable English task_key values for internal verification.
    ready_keys = [c.label for c in checks if c.status == "READY"]
    limited_keys = [c.label for c in checks if c.status != "READY"]
    missing = [f"{c.label}：{c.detail}" for c in checks if c.status != "READY"]

    if not telemetry_ok:
        overall: ReadinessStatus = "INSUFFICIENT"
    elif len(ready_keys) == len(TASK_KEYS):
        overall = "READY"
    elif not ready_keys:
        overall = "INSUFFICIENT"
    else:
        overall = "PARTIAL"

    return WoundReadiness(
        status=overall,
        label=_READINESS_LABELS[overall],
        recent_24h_valid_count=int(trend.recent_24h_valid_count),
        latest_valid_reading_at=trend.latest_recorded_at,
        measurement_count=int(healing.measurement_count),
        measurement_span_hours=float(healing.measurement_span_hours),
        kinetics_available=(
            healing.latest_lacs_release_rate_pct is not None
            or healing.latest_zfms_pod_activity is not None
            or healing.latest_zfms_sod_activity is not None
        ),
        forecast_eligible=bool(healing.forecast_eligible),
        forecast_status=healing.forecast_status,
        missing_items=missing,
        supported_tasks=ready_keys,
        limited_tasks=limited_keys,
        task_checks=checks,
    )


def reconcile_forecast_eligibility(
    trend: TrendAnalysisResult, healing: HealingAssessmentResult
) -> None:
    """Apply the shared recent-24h telemetry gate before any forecast readiness/L4 check."""
    if trend.recent_24h_valid_count >= REQUIRED_24H_VALID_COUNT:
        return
    message = (
        f"近 24 小时有效 (VALID) 遥测样本不足 {REQUIRED_24H_VALID_COUNT} 条"
        f"（当前仅 {trend.recent_24h_valid_count} 条）"
    )
    if message not in healing.missing_sufficiency_items:
        healing.missing_sufficiency_items.append(message)
    healing.forecast_eligible = False
    healing.forecast_status = "INSUFFICIENT_DATA"
    healing.predicted_healing_days = None
    healing.predicted_healing_range_days = None


def legacy_requested_tasks(intent: Any) -> list[str]:
    """Stable compatibility mapping for callers that did not populate requested_tasks."""
    requested = list(getattr(intent, "requested_tasks", []) or [])
    if requested:
        return [task for task in requested if task in TASK_LABELS]
    if getattr(intent, "requires_forecast", False):
        return ["healing_forecast"]
    return ["microenv_interpretation", "infection_trend"]


def requested_task_checks(readiness: WoundReadiness, requested: list[str]) -> list[TaskCheck]:
    wanted = [task for task in requested if task in TASK_LABELS] or legacy_requested_tasks(
        type("IntentStub", (), {"requested_tasks": [], "requires_forecast": False})()
    )
    by_key = {check.task_key: check for check in readiness.task_checks}
    return [by_key[task] for task in wanted if task in by_key]
