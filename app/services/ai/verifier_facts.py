"""GroundTruth bundle and 3-category metric fact resolvers (telemetry, macro/forecast, kinetics)."""

from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import IntentPlan
from app.services.ai.schemas import MetricReference
from app.services.ai.trend_service import TrendAnalysisResult
from app.services.data_provenance import REAL_TELEMETRY_SOURCES
from app.services.rag.schemas import LiteratureEvidence

KINETICS_METRIC_KEYS: frozenset[str] = frozenset(
    {
        "lacs_release_rate_pct",
        "cumulative_lacs_release_pct",
        "zfms_pod_activity",
        "zfms_sod_activity",
        "risk_score",
    }
)

_MACRO_AREA_KEYS: frozenset[str] = frozenset(
    {
        "initial_area_cm2",
        "latest_area_cm2",
        "area_change_pct",
        "measurement_count",
    }
)

_FORECAST_KEYS: frozenset[str] = frozenset(
    {
        "predicted_healing_days",
        "predicted_healing_low_days",
        "predicted_healing_high_days",
    }
)


@dataclass(frozen=True, slots=True)
class ResolvedFact:
    """Resolved GroundTruth target for a single `MetricReference`."""

    label: str
    expected_value: float
    expected_unit: str
    precision: int
    minor_abs_tol: float
    minor_rel_tol: float
    check_time_window: bool = False
    other_stats: dict[str, float] = field(default_factory=dict)
    extra_context: str = ""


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


def _validate_model_version(ref: MetricReference, gt: ClinicalGroundTruth) -> str | None:
    """Validate `model_version` whenever explicitly declared on a reference."""
    if (
        ref.model_version is not None
        and ref.model_version.strip()
        and ref.model_version.strip() != gt.healing.model_version
    ):
        return (
            f"指标 '{ref.metric_key.strip()}' 的模型版本冲突：草稿声明 '{ref.model_version}'，"
            f"与 GroundTruth '{gt.healing.model_version}' 不一致"
        )
    return None


def _telemetry_minor_tolerance(key: str, precision: int) -> float:
    if precision >= 2:
        return 0.05
    return 0.5 if key == "humidity" else 2.5


def _resolve_telemetry_fact(
    key: str,
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    """Category 1: Resolve one of the 6 telemetry biomarkers (delta or window stat)."""
    spec = METRIC_REGISTRY[key]
    if (
        ref.data_source
        and gt.trend.context_mode == "DEMO_SIMULATION"
        and ref.data_source.strip().upper() in REAL_TELEMETRY_SOURCES
    ):
        return (
            None,
            f"指标 {spec.label} 溯源冲突：当前为仿真演示上下文，"
            f"草稿不得标注为真实硬件来源 '{ref.data_source}'",
        )

    tol = _telemetry_minor_tolerance(key, spec.precision)
    if ref.stat_type == "delta":
        deltas = [
            assoc.metric_deltas[key]
            for assoc in gt.trend.temporal_associations
            if key in assoc.metric_deltas
        ]
        if not deltas:
            return (
                None,
                f"草稿引用了 {spec.label} 变化量 {ref.value}{spec.unit}，"
                "但当前窗口无对应护理干预前后变化 GroundTruth",
            )
        closest_delta = min(deltas, key=lambda d: abs(d - ref.value))
        return (
            ResolvedFact(
                label=f"{spec.label}(delta)",
                expected_value=closest_delta,
                expected_unit=spec.unit,
                precision=spec.precision,
                minor_abs_tol=tol,
                minor_rel_tol=0.03,
                check_time_window=True,
                extra_context=f"干预前后变化 GroundTruth={closest_delta} {spec.unit}",
            ),
            None,
        )

    stat = gt.trend.metrics.get(key)
    if stat is None:
        return (
            None,
            f"草稿引用了 {spec.label}={ref.value}{spec.unit}，但当前窗口无实测 GroundTruth",
        )

    stat_map: dict[str, float] = {
        "latest": stat.latest,
        "mean": stat.mean,
        "min": stat.min_val,
        "max": stat.max_val,
    }
    if ref.stat_type not in stat_map:
        return (
            None,
            f"{spec.label} 不支持统计类型 '{ref.stat_type}'（允许：latest/mean/min/max/delta）",
        )

    expected = stat_map[ref.stat_type]
    other_stats = {k: v for k, v in stat_map.items() if k != ref.stat_type}
    return (
        ResolvedFact(
            label=f"{spec.label}({ref.stat_type})",
            expected_value=expected,
            expected_unit=spec.unit,
            precision=spec.precision,
            minor_abs_tol=tol,
            minor_rel_tol=0.03,
            check_time_window=True,
            other_stats=other_stats,
            extra_context=(
                f"{ref.stat_type}={expected} {spec.unit}"
                f"（最新 {stat.latest} / 均值 {stat.mean} / "
                f"范围 {stat.min_val}~{stat.max_val}）"
            ),
        ),
        None,
    )


def _resolve_macro_area_fact(
    key: str,
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    """Category 2a: Resolve macro wound area and longitudinal measurement count facts."""
    if key == "initial_area_cm2":
        if ref.stat_type not in {"value", "latest"}:
            return None, f"基线创面面积不支持统计类型 '{ref.stat_type}'"
        return (
            ResolvedFact(
                label="基线创面面积",
                expected_value=gt.healing.initial_area_cm2,
                expected_unit="cm²",
                precision=2,
                minor_abs_tol=0.05,
                minor_rel_tol=0.02,
                extra_context=f"基线面积 {gt.healing.initial_area_cm2:.2f} cm²",
            ),
            None,
        )

    if key == "latest_area_cm2":
        if ref.stat_type not in {"latest", "value"}:
            return None, f"最新创面面积不支持统计类型 '{ref.stat_type}'"
        if gt.healing.latest_area_cm2 is None:
            return None, "草稿引用了最新创面面积，但 GroundTruth 无可用宏观测量记录"
        return (
            ResolvedFact(
                label="最新创面面积",
                expected_value=gt.healing.latest_area_cm2,
                expected_unit="cm²",
                precision=2,
                minor_abs_tol=0.05,
                minor_rel_tol=0.02,
                extra_context=f"最新实测面积 {gt.healing.latest_area_cm2:.2f} cm²",
            ),
            None,
        )

    if key == "area_change_pct":
        if ref.stat_type not in {"delta", "value", "latest"}:
            return None, f"创面面积变化率不支持统计类型 '{ref.stat_type}'"
        if gt.healing.area_change_pct is None:
            return None, "草稿引用了创面面积变化率，但 GroundTruth 暂无有效面积变化计算"
        return (
            ResolvedFact(
                label="创面面积较基线变化率",
                expected_value=gt.healing.area_change_pct,
                expected_unit="%",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                extra_context=f"面积变化率 {gt.healing.area_change_pct:+.1f}%",
            ),
            None,
        )

    if ref.stat_type not in {"value", "latest"}:
        return None, f"宏观测量随访次数不支持统计类型 '{ref.stat_type}'"
    return (
        ResolvedFact(
            label="宏观测量随访次数",
            expected_value=float(gt.healing.measurement_count),
            expected_unit="次",
            precision=0,
            minor_abs_tol=0.0,
            minor_rel_tol=0.0,
            extra_context=f"随访次数 {gt.healing.measurement_count} 次",
        ),
        None,
    )


def _resolve_predicted_healing_days(
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    if not gt.healing.forecast_eligible or gt.healing.predicted_healing_days is None:
        return None, "草稿引用了愈合周期预测天数，但当前 GroundTruth 不满足个体愈合预测条件"
    lo_hi = gt.healing.predicted_healing_range_days
    if ref.stat_type in {"value", "latest"}:
        others = {"range_low": lo_hi[0], "range_high": lo_hi[1]} if lo_hi is not None else {}
        return (
            ResolvedFact(
                label="预计参考愈合周期",
                expected_value=gt.healing.predicted_healing_days,
                expected_unit="天",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                other_stats=others,
                extra_context=f"预计愈合 {gt.healing.predicted_healing_days:.1f} 天",
            ),
            None,
        )
    if ref.stat_type == "range_low" and lo_hi is not None:
        return (
            ResolvedFact(
                label="预计愈合周期下限",
                expected_value=lo_hi[0],
                expected_unit="天",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                other_stats={
                    "value": gt.healing.predicted_healing_days,
                    "range_high": lo_hi[1],
                },
                extra_context=f"预计愈合区间下限 {lo_hi[0]:.1f} 天",
            ),
            None,
        )
    if ref.stat_type == "range_high" and lo_hi is not None:
        return (
            ResolvedFact(
                label="预计愈合周期上限",
                expected_value=lo_hi[1],
                expected_unit="天",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                other_stats={
                    "value": gt.healing.predicted_healing_days,
                    "range_low": lo_hi[0],
                },
                extra_context=f"预计愈合区间上限 {lo_hi[1]:.1f} 天",
            ),
            None,
        )
    return None, f"预计愈合周期不支持统计类型 '{ref.stat_type}'"


def _resolve_healing_forecast_fact(
    key: str,
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    """Category 2b: Resolve individual healing forecast duration and bounds."""
    if key == "predicted_healing_days":
        return _resolve_predicted_healing_days(ref, gt)

    is_low = key == "predicted_healing_low_days"
    allowed_stats = (
        {"range_low", "min", "value", "latest"}
        if is_low
        else {"range_high", "max", "value", "latest"}
    )
    bound_label = "预计愈合周期下限" if is_low else "预计愈合周期上限"
    missing_label = "愈合周期预测下限" if is_low else "愈合周期预测上限"
    if ref.stat_type not in allowed_stats:
        return None, f"{bound_label}不支持统计类型 '{ref.stat_type}'"
    if not gt.healing.forecast_eligible or gt.healing.predicted_healing_range_days is None:
        return None, f"草稿引用了{missing_label}，但 GroundTruth 无可用预测区间"
    lo, hi = gt.healing.predicted_healing_range_days
    return (
        ResolvedFact(
            label=bound_label,
            expected_value=lo if is_low else hi,
            expected_unit="天",
            precision=1,
            minor_abs_tol=0.2,
            minor_rel_tol=0.02,
            other_stats={"range_high": hi} if is_low else {"range_low": lo},
            extra_context=f"预计愈合区间 {lo:.1f}–{hi:.1f} 天",
        ),
        None,
    )


def _resolve_kinetics_fact(
    key: str,
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    """Category 3: Resolve 4% LACS / ZFMs kinetics and infection risk score facts."""
    if ref.stat_type not in {"latest", "value"}:
        return None, f"动力学指标 '{key}' 不支持统计类型 '{ref.stat_type}'"

    if key == "cumulative_lacs_release_pct":
        has_kinetics_session = (
            gt.healing.active_session_id is not None
            or gt.healing.latest_lacs_release_rate_pct is not None
            or gt.healing.cumulative_lacs_release_pct > 0.0
        )
        if not has_kinetics_session:
            return None, "草稿引用了累计 LACS 释药率，但 GroundTruth 暂无活跃监测会话动力学"
        return (
            ResolvedFact(
                label="累计 LACS 释药率",
                expected_value=gt.healing.cumulative_lacs_release_pct,
                expected_unit="%",
                precision=2,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                extra_context=f"累计释药 {gt.healing.cumulative_lacs_release_pct:.2f}%",
            ),
            None,
        )

    if key == "risk_score":
        if gt.healing.latest_risk_score is None:
            return None, "草稿引用了感染风险评分，但 GroundTruth 当前无有效动力学评分"
        return (
            ResolvedFact(
                label="感染风险评分",
                expected_value=float(gt.healing.latest_risk_score),
                expected_unit="分",
                precision=0,
                minor_abs_tol=0.0,
                minor_rel_tol=0.0,
                extra_context=f"风险评分 {gt.healing.latest_risk_score} 分",
            ),
            None,
        )

    pct_specs: dict[str, tuple[float | None, str, str]] = {
        "lacs_release_rate_pct": (
            gt.healing.latest_lacs_release_rate_pct,
            "LACS 释药速率",
            "草稿引用了 LACS 释药速率，但 GroundTruth 暂无有效动力学推演记录",
        ),
        "zfms_pod_activity": (
            gt.healing.latest_zfms_pod_activity,
            "ZFMs POD 活性",
            "草稿引用了 ZFMs POD 活性，但 GroundTruth 暂无有效动力学推演记录",
        ),
        "zfms_sod_activity": (
            gt.healing.latest_zfms_sod_activity,
            "ZFMs SOD 活性",
            "草稿引用了 ZFMs SOD 活性，但 GroundTruth 暂无有效动力学推演记录",
        ),
    }
    value, label, missing_err = pct_specs[key]
    if value is None:
        return None, missing_err
    return (
        ResolvedFact(
            label=label,
            expected_value=value,
            expected_unit="%",
            precision=1,
            minor_abs_tol=0.2,
            minor_rel_tol=0.02,
            extra_context=f"{label} {value:.1f}%",
        ),
        None,
    )


def resolve_metric_fact(
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[ResolvedFact | None, str | None]:
    """Resolve a `MetricReference` against the unified 3-category GroundTruth fact table."""
    version_error = _validate_model_version(ref, gt)
    if version_error is not None:
        return None, version_error

    key = ref.metric_key.strip()
    if key in METRIC_REGISTRY:
        return _resolve_telemetry_fact(key, ref, gt)
    if key in _MACRO_AREA_KEYS:
        return _resolve_macro_area_fact(key, ref, gt)
    if key in _FORECAST_KEYS:
        return _resolve_healing_forecast_fact(key, ref, gt)
    if key in KINETICS_METRIC_KEYS:
        return _resolve_kinetics_fact(key, ref, gt)
    return None, f"未知指标键 '{ref.metric_key}'"
