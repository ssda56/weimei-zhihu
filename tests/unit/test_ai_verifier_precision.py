"""Regression tests for rendered corrections, evidence notes and clinical scope."""

import pytest

from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.schemas.common import VerificationStatus as Status
from app.services.ai import verifier
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import IntentPlan
from app.services.ai.schemas import (
    DraftClaim,
    MetricReference,
    StructuredClinicalDraft,
    VerificationResult,
)
from app.services.ai.trend_service import MetricTrendStat, TrendAnalysisResult
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft


@pytest.fixture
def gt() -> ClinicalGroundTruth:
    metrics = {}
    for key, value in (("ph", 6.8), ("glucose", 6.82), ("temp", 36.5), ("ros", 36.5)):
        spec = METRIC_REGISTRY[key]
        metrics[key] = MetricTrendStat(
            metric_key=key,
            label=spec.label,
            unit=spec.unit,
            latest=value,
            mean=value,
            min_val=value,
            max_val=value,
            std_dev=0,
            slope_per_hour=0,
            direction="stable",
            abnormal_level="normal",
        )
    wound = dict(wound_id=1, wound_code="W1", wound_type="DIABETIC_FOOT", wound_site="足部")
    return ClinicalGroundTruth(
        **wound,
        role=UserRole.DOCTOR,
        intent=IntentPlan(time_window_hours=48),
        trend=TrendAnalysisResult(
            wound_id=1,
            time_window_hours=48,
            valid_count=8,
            suspect_count=0,
            invalid_excluded_count=0,
            recent_24h_valid_count=5,
            span_hours=42,
            metrics=metrics,
        ),
        healing=HealingAssessmentResult(
            **wound,
            current_stage="INFLAMMATION",
            initial_area_cm2=5,
            measurement_count=3,
            measurement_span_hours=72,
            forecast_eligible=True,
        ),
    )


def check(gt: ClinicalGroundTruth, text: str, *refs: MetricReference) -> VerificationResult:
    claim = DraftClaim(statement=text, claim_type="OBSERVATION", metric_refs=list(refs))
    return verify_clinical_draft(StructuredClinicalDraft(claims=[claim], summary_md=text), gt)


def ref(key: str, value: float, unit: str, window: str = "48h") -> MetricReference:
    return MetricReference(metric_key=key, value=value, unit=unit, time_window=window)


def test_equal_numbers_distinct_metrics(gt: ClinicalGroundTruth) -> None:
    result = check(
        gt, "pH 6.80，局部血糖 6.80 mmol/L。", ref("ph", 6.8, "pH"), ref("glucose", 6.8, "mmol/L")
    )
    assert result.status == Status.CORRECTED
    assert "- pH 6.80，局部血糖 6.82 mmol/L。" in result.verified_markdown
    result = check(
        gt, "温度 36.5 °C，ROS 36.5 °C，需复核。", ref("temp", 36.5, "°C"), ref("ros", 36.5, "°C")
    )
    assert result.status == Status.CORRECTED
    assert "- 温度 36.5 °C，ROS 36.5 μmol/L，需复核。" in result.verified_markdown


@pytest.mark.parametrize("window", ["12h", "12 小时", "12小时", "12 H", "12.0h"])
def test_window_body(gt: ClinicalGroundTruth, window: str) -> None:
    result = check(gt, f"近{window} pH 6.80，12h 内复核。", ref("ph", 6.8, "pH", "12h"))
    assert result.status == Status.CORRECTED
    assert "- 近48h pH 6.80，48h 内复核。" in result.verified_markdown
    assert "时间窗表述与元数据已由 '12h' 对齐至 '48h'" in result.verified_markdown


def test_metadata_only(gt: ClinicalGroundTruth) -> None:
    result = check(gt, "pH 6.80。", ref("ph", 6.8, "pH", "24h"))
    assert result.status == Status.CORRECTED
    assert "- pH 6.80。" in result.verified_markdown
    assert "结构化时间窗元数据由 '24h' 对齐至 '48h'" in result.verified_markdown


@pytest.mark.parametrize(
    ("text", "metric"),
    [
        ("持续监测。", ref("ph", 6.82, "pH")),
        ("pH 6.82，pH 6.82。", ref("ph", 6.82, "pH")),
        ("pH 6.80。", ref("glucose", 6.80, "mmol/L")),
        ("血糖 6.82。", ref("glucose", 6.82, "mg/dL")),
        ("近12h pH 6.80，**12** 小时。", ref("ph", 6.8, "pH", "12h")),
    ],
)
def test_unresolved_corrections_fail(
    gt: ClinicalGroundTruth, text: str, metric: MetricReference
) -> None:
    result = check(gt, text, metric)
    assert result.status == Status.FAILED
    assert not result.layers[0].passed
    assert not result.layers[0].corrections


def test_rendered_claim_required(gt: ClinicalGroundTruth, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        verifier, "render_verified_markdown_from_claims", lambda *_: "近48h 血糖 6.80 mmol/L"
    )
    result = check(gt, "近12h pH 6.81。", ref("ph", 6.81, "pH", "12h"))
    assert result.status == Status.FAILED and not result.layers[0].passed


def test_limitations_and_status(gt: ClinicalGroundTruth) -> None:
    assert check(gt, "继续观察。").status == Status.PASSED
    gt.trend.suspect_count = 1
    assert check(gt, "继续观察。").status == Status.PARTIAL
    rounded = check(gt, "pH 6.81。", ref("ph", 6.81, "pH"))
    gt.trend.suspect_count = 0
    gt.trend.valid_count = 2
    gt.healing.forecast_eligible = False
    stripped = check(gt, "继续观察[99]。")
    for result in (rounded, stripped):
        assert result.status == Status.CORRECTED
        assert "校验自动修正记录" in result.verified_markdown
        assert "数据局限提示" in result.verified_markdown
    assert "SUSPECT" in rounded.verified_markdown
    assert "VALID 读数仅 2 条" in stripped.verified_markdown
    assert "宏观测量" in stripped.verified_markdown
    assert "[99]" not in stripped.verified_markdown


@pytest.mark.parametrize(
    "text",
    [
        "目前不能确诊为感染，需要进一步评估。",
        "不可以确诊为感染。",
        "请勿立即静注万古霉素 500mg。",
        "监测结果不构成确诊为细菌感染的依据，建议进一步病原学检查。",
        "不能直接证明换贴片导致 ROS 回落。",
        "患者切勿在家自行清创，请勿自行停用抗生素。",
    ],
)
def test_disclaimers(gt: ClinicalGroundTruth, text: str) -> None:
    gt.role = UserRole.PATIENT
    assert check(gt, text).status == Status.PASSED


@pytest.mark.parametrize(
    "text",
    [
        "明确确诊为 MRSA 感染",
        "可以确诊为细菌感染",
        "虽然当前资料有限，但已经确诊为感染。",
        "虽然不能确定，但已经确诊为感染。",
        "目前不能确诊为感染；然而可以确诊为感染。",
        "不能确诊为感染。不过已经确诊为感染。",
        "立即静注万古霉素 500mg",
        "禁止口服，但立即静注万古霉素 500mg。",
        "不能直接证明，然而直接证明换贴片导致 ROS 回落。",
        "并非不能确诊为感染。",
        "不要自行停用抗生素，不过可以自行减量胰岛素。",
        "100%治愈",
        "直接证明换贴片导致 ROS 下降",
        "该患者创面将缩短 40%",
        "建议在家自行清创",
        "可以自行停用抗生素",
        "可以自行减量胰岛素",
        "切勿自行清创，但可以自行停用抗生素。",
        "不可自行停用抗生素，建议在家自行清创。",
    ],
)
def test_red_lines(gt: ClinicalGroundTruth, text: str) -> None:
    gt.role = UserRole.PATIENT
    result = check(gt, text)
    assert result.status == Status.FAILED
    assert not result.layers[4].passed
