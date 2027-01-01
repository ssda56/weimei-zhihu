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


def _add_trend_metric(gt: ClinicalGroundTruth, key: str, value: float) -> None:
    spec = METRIC_REGISTRY[key]
    gt.trend.metrics[key] = MetricTrendStat(
        metric_key=key,
        label=spec.label,
        unit=spec.unit,
        latest=value,
        mean=value,
        min_val=value,
        max_val=value,
        std_dev=0.0,
        slope_per_hour=0.0,
        direction="stable",
        abnormal_level="normal",
    )


def test_p0_05_chinese_adjacent_prefixes_and_bare_metric_values_are_bound(
    gt: ClinicalGroundTruth,
) -> None:
    tokens = verifier._extract_clinical_numeric_tokens("创面pH为9.20。局部pH: 7.5。")
    assert [(t.value, t.unit, t.metric_hint) for t in tokens] == [
        (9.2, "pH", "ph"),
        (7.5, "pH", "ph"),
    ]
    bad = check(gt, "创面pH为9.20。", ref("ph", 9.20, "pH"))
    assert bad.status == Status.FAILED
    assert not bad.layers[0].passed
    good = check(gt, "创面pH为6.80。", ref("ph", 6.80, "pH"))
    assert good.status == Status.PASSED

    pod = verifier._extract_clinical_numeric_tokens("纳米酶POD活性99")
    assert pod and pod[0].value == 99.0 and pod[0].metric_hint == "zfms_pod_activity"
    assert check(gt, "纳米酶POD活性99。").status == Status.FAILED


def test_p0_05_chinese_units_normalize_and_ms_does_not_mask_ms_per_cm(
    gt: ClinicalGroundTruth,
) -> None:
    assert verifier._canonicalize_unit("摄氏度") == "°C"
    assert verifier._canonicalize_unit("℃") == "°C"
    assert verifier._canonicalize_unit("微摩尔每升") == "μmol/L"
    assert verifier._canonicalize_unit("µM") == "μmol/L"
    assert verifier._canonicalize_unit("mM") == "mmol/L"
    assert verifier._canonicalize_unit("毫西门子/厘米") == "mS/cm"
    assert verifier._canonicalize_unit("平方厘米") == "cm²"
    assert verifier._canonicalize_unit("百分之") == "%"

    bad_temp = check(gt, "创面温度为42摄氏度。", ref("temp", 42.0, "摄氏度"))
    assert bad_temp.status == Status.FAILED
    assert not bad_temp.layers[0].passed
    good_temp = check(gt, "创面温度为36.5摄氏度。", ref("temp", 36.5, "摄氏度"))
    assert good_temp.status == Status.CORRECTED
    body = good_temp.verified_markdown.split("> **校验自动修正记录**", 1)[0]
    assert "36.5°C" in body and "摄氏度" not in body

    canonical_ref_temp = check(gt, "创面温度为36.5摄氏度。", ref("temp", 36.5, "°C"))
    assert canonical_ref_temp.status == Status.CORRECTED

    gt.healing.latest_lacs_release_rate_pct = 62.5
    percent = check(
        gt,
        "4% LACS 瞬时释药速率百分之62.5。",
        MetricReference(
            metric_key="lacs_release_rate_pct",
            value=62.5,
            unit="%",
            stat_type="latest",
            time_window="48h",
        ),
    )
    assert percent.status == Status.CORRECTED
    percent_body = percent.verified_markdown.split("> **校验自动修正记录**", 1)[0]
    assert "百分之" not in percent_body
    assert "62.5%" in percent_body

    _add_trend_metric(gt, "conductivity", 10.0)
    conductance_tokens = verifier._extract_clinical_numeric_tokens("创面电导率为99.9 mS/cm。")
    assert [(t.value, t.unit) for t in conductance_tokens] == [(99.9, "mS/cm")]
    bad_cond = check(gt, "创面电导率为99.9 mS/cm。", ref("conductivity", 99.9, "mS/cm"))
    assert bad_cond.status == Status.FAILED
    assert not bad_cond.layers[0].passed

    bare_tokens = verifier._extract_clinical_numeric_tokens(
        "创面温度为42，局部血糖为12.5，活性氧为400，创面湿度为85，电导率为15，创面面积为9.5。"
    )
    assert [(t.value, t.unit) for t in bare_tokens] == [
        (42.0, "°C"),
        (12.5, "mmol/L"),
        (400.0, "μmol/L"),
        (85.0, "%"),
        (15.0, "mS/cm"),
        (9.5, "cm²"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "近12h pH 6.80。",
        "最近12小时监测显示 pH 6.80。",
        "过去24小时 pH 6.80。",
        "12h内均值 pH 6.80。",
    ],
)
def test_p0_05_body_monitoring_window_conflict_fails(gt: ClinicalGroundTruth, text: str) -> None:
    result = check(gt, text, ref("ph", 6.8, "pH", "48h"))
    assert result.status == Status.FAILED
    assert not result.layers[0].passed
    assert "时间窗" in result.layers[0].message


def test_p0_05_non_monitoring_durations_are_excluded_from_window_scan(
    gt: ClinicalGroundTruth,
) -> None:
    text = (
        "2024年文献提示：ESP32-S3（WD-01，v1.0）采用 4% LACS，贴片 72 小时仅为耗材参考使用上限，"
        "换药间隔 24 小时，72h / 1min = 4320 倍；当前创面 pH 6.80。"
    )
    assert verifier._extract_clinical_numeric_tokens(text)[0].value == 6.80
    result = check(gt, text, ref("ph", 6.8, "pH", "48h"))
    assert result.status == Status.PASSED
    for snippet in ("2024年", "(2024)", "[1]", "ESP32-S3", "WD-01", "v1.0", "贴片 72 小时"):
        assert verifier._extract_clinical_numeric_tokens(snippet) == []


@pytest.mark.parametrize("text", ["   ", "。！？", "**—**", "\n\t"])
def test_p0_05_blank_or_punctuation_only_claim_is_rejected(
    gt: ClinicalGroundTruth, text: str
) -> None:
    result = check(gt, text)
    assert result.status == Status.FAILED
    assert not result.layers[0].passed
    assert "空白声明" in result.layers[0].message


def test_p0_05_metric_hint_blocks_same_value_cross_metric_binding(
    gt: ClinicalGroundTruth,
) -> None:
    result = check(gt, "局部血糖 6.80 pH。", ref("ph", 6.8, "pH"))
    assert result.status == Status.FAILED
    assert not result.layers[0].passed


def test_p0_05_contradictory_stat_label_is_rejected(gt: ClinicalGroundTruth) -> None:
    gt.trend.metrics["ph"].mean = 6.70
    result = check(gt, "创面 pH 均值 6.80。", ref("ph", 6.8, "pH"))
    assert result.status == Status.FAILED
    assert not result.layers[0].passed
    assert "统计口径表述冲突" in result.layers[0].message


@pytest.mark.parametrize("window", ["   ", "abc", "12min"])
def test_p0_05_invalid_time_window_metadata_rejected(gt: ClinicalGroundTruth, window: str) -> None:
    result = check(gt, "pH 6.80。", ref("ph", 6.8, "pH", window))
    assert result.status == Status.FAILED
    assert not result.layers[0].passed


def test_p0_05_second_pass_rejects_residual_old_value(gt: ClinicalGroundTruth) -> None:
    result = check(gt, "pH 6.81，另复测 6.81。", ref("ph", 6.81, "pH"))
    assert result.status == Status.FAILED
    assert not result.layers[0].passed
    assert not result.layers[0].corrections
    assert "二次核验" in result.layers[0].message


def test_p0_05_second_pass_is_read_only_and_checks_rendered_bodies(
    gt: ClinicalGroundTruth,
) -> None:
    claim = DraftClaim(
        statement="创面 pH 6.80。",
        claim_type="OBSERVATION",
        metric_refs=[ref("ph", 6.8, "pH")],
    )
    rendered = verifier.render_verified_markdown_from_claims([claim], gt)
    assert verifier._second_pass_l1_issues([claim], rendered, gt) == []
    assert verifier._second_pass_l1_issues([claim], rendered.replace("6.80", "6.81"), gt)


def test_p0_05_reasonable_rounding_still_corrects(gt: ClinicalGroundTruth) -> None:
    result = check(gt, "pH 6.81。", ref("ph", 6.81, "pH"))
    assert result.status == Status.CORRECTED
    assert "6.80 pH" in result.verified_markdown


def _set_trend_stat(
    gt: ClinicalGroundTruth,
    key: str,
    *,
    latest: float,
    mean: float,
    min_val: float | None = None,
    max_val: float | None = None,
) -> None:
    spec = METRIC_REGISTRY[key]
    lo = min(latest, mean) if min_val is None else min_val
    hi = max(latest, mean) if max_val is None else max_val
    gt.trend.metrics[key] = MetricTrendStat(
        metric_key=key,
        label=spec.label,
        unit=spec.unit,
        latest=latest,
        mean=mean,
        min_val=lo,
        max_val=hi,
        std_dev=round(abs(hi - lo) / 2.0, spec.precision),
        slope_per_hour=0.0,
        direction="stable",
        abnormal_level="normal",
    )


def test_phase_e_latest_close_to_mean_control(gt: ClinicalGroundTruth) -> None:
    """Latest and mean differing by 0.01 (or <= 0.005 unrounded) must pass when accurately bound
    and fail when stat_type or body stat label is swapped."""
    _set_trend_stat(gt, "ph", latest=7.06, mean=7.05, min_val=7.04, max_val=7.07)

    # Positive control: accurate latest + mean pair passes cleanly
    ok = check(
        gt,
        "创面 pH **7.06 pH**（均值 7.05 pH，趋势平稳）。",
        MetricReference(
            metric_key="ph", value=7.06, unit="pH", time_window="48h", stat_type="latest"
        ),
        MetricReference(
            metric_key="ph", value=7.05, unit="pH", time_window="48h", stat_type="mean"
        ),
    )
    assert ok.status == Status.PASSED

    # Positive control: unrounded latest=7.065 (displays 7.07) and mean=7.061 (displays 7.06)
    # where |7.06 - 7.065| == 0.005 <= tolerance must not falsely flag "均值 7.06" against latest.
    close_gt = gt.model_copy(deep=True)
    _set_trend_stat(close_gt, "ph", latest=7.065, mean=7.061, min_val=7.060, max_val=7.070)
    close_ok = check(
        close_gt,
        "创面 pH **7.07 pH**（均值 7.06 pH，趋势平稳）。",
        MetricReference(
            metric_key="ph", value=7.065, unit="pH", time_window="48h", stat_type="latest"
        ),
        MetricReference(
            metric_key="ph", value=7.061, unit="pH", time_window="48h", stat_type="mean"
        ),
    )
    assert close_ok.status == Status.PASSED

    # Negative control 1: ref.value equals mean (7.05) while stat_type="latest" (7.06) -> FAILED
    swapped_ref = check(
        gt,
        "创面 pH 最新 7.05 pH。",
        MetricReference(
            metric_key="ph", value=7.05, unit="pH", time_window="48h", stat_type="latest"
        ),
    )
    assert swapped_ref.status == Status.FAILED
    assert not swapped_ref.layers[0].passed
    assert "统计口径冲突" in swapped_ref.layers[0].message

    # Negative control 2: body labels latest (7.06) as "均值" -> FAILED
    swapped_label = check(
        gt,
        "创面 pH 均值 7.06 pH。",
        MetricReference(
            metric_key="ph", value=7.06, unit="pH", time_window="48h", stat_type="latest"
        ),
    )
    assert swapped_label.status == Status.FAILED
    assert not swapped_label.layers[0].passed
    assert "统计口径表述冲突" in swapped_label.layers[0].message


def test_phase_e_multi_metric_equal_value_control(gt: ClinicalGroundTruth) -> None:
    """Equal numbers across distinct metrics must not cross-trigger stat-label conflicts,
    while true same-metric conflicts and unbound duplicates still fail."""
    _set_trend_stat(gt, "ph", latest=7.06, mean=7.05, min_val=7.04, max_val=7.07)
    _set_trend_stat(gt, "conductivity", latest=7.06, mean=7.06, min_val=7.04, max_val=7.08)
    _set_trend_stat(gt, "glucose", latest=7.13, mean=7.13, min_val=7.07, max_val=7.17)

    # Positive control 1: cross-unit equal values (pH latest=7.06 vs conductivity mean=7.06)
    cross_unit = check(
        gt,
        "创面 pH **7.06 pH**（均值 7.05 pH，趋势平稳）；"
        "渗出液电导率 **7.06 mS/cm**（均值 7.06 mS/cm，趋势平稳）。",
        MetricReference(
            metric_key="ph", value=7.06, unit="pH", time_window="48h", stat_type="latest"
        ),
        MetricReference(
            metric_key="ph", value=7.05, unit="pH", time_window="48h", stat_type="mean"
        ),
        MetricReference(
            metric_key="conductivity",
            value=7.06,
            unit="mS/cm",
            time_window="48h",
            stat_type="latest",
        ),
        MetricReference(
            metric_key="conductivity", value=7.06, unit="mS/cm", time_window="48h", stat_type="mean"
        ),
    )
    assert cross_unit.status == Status.PASSED

    # Positive control 2: same-unit (%) equal values across humidity and LACS release rate
    _set_trend_stat(gt, "humidity", latest=68.2, mean=68.0, min_val=67.8, max_val=68.4)
    gt.healing.latest_lacs_release_rate_pct = 68.2
    same_unit = check(
        gt,
        "渗出液湿润度 **68.2 %**（均值 68.0 %）；4% LACS 瞬时释药速率 **68.2%**。",
        MetricReference(
            metric_key="humidity", value=68.2, unit="%", time_window="48h", stat_type="latest"
        ),
        MetricReference(
            metric_key="humidity", value=68.0, unit="%", time_window="48h", stat_type="mean"
        ),
        MetricReference(
            metric_key="lacs_release_rate_pct",
            value=68.2,
            unit="%",
            time_window="48h",
            stat_type="latest",
            model_version=gt.healing.model_version,
        ),
    )
    assert same_unit.status == Status.PASSED

    # Negative control 1: real pH stat-label conflict still fails even when conductivity=7.06
    bad_ph_label = check(
        gt,
        "创面 pH 均值 7.06 pH；渗出液电导率 **7.06 mS/cm**（均值 7.06 mS/cm）。",
        MetricReference(
            metric_key="ph", value=7.06, unit="pH", time_window="48h", stat_type="latest"
        ),
        MetricReference(
            metric_key="conductivity",
            value=7.06,
            unit="mS/cm",
            time_window="48h",
            stat_type="latest",
        ),
        MetricReference(
            metric_key="conductivity", value=7.06, unit="mS/cm", time_window="48h", stat_type="mean"
        ),
    )
    assert bad_ph_label.status == Status.FAILED
    assert not bad_ph_label.layers[0].passed
    assert "统计口径表述冲突" in bad_ph_label.layers[0].message

    # Negative control 2: binding only pH 7.06 cannot silently cover conductivity 7.06 mS/cm
    unbound_other = check(
        gt,
        "创面 pH 7.06 pH；渗出液电导率 7.06 mS/cm。",
        MetricReference(
            metric_key="ph", value=7.06, unit="pH", time_window="48h", stat_type="latest"
        ),
    )
    assert unbound_other.status == Status.FAILED
    assert not unbound_other.layers[0].passed


@pytest.mark.parametrize(
    ("metric_key", "value", "alias_unit", "canonical_unit", "statement"),
    [
        ("temp", 36.5, "℃", "°C", "创面温度 36.5 ℃。"),
        ("ros", 36.5, "µM", "μmol/L", "活性氧 ROS 36.5 µM。"),
        ("glucose", 6.82, "mM", "mmol/L", "局部葡萄糖 6.82 mM。"),
        ("conductivity", 7.12, "毫西门子/厘米", "mS/cm", "渗出液电导率 7.12 毫西门子/厘米。"),
    ],
)
def test_phase_e_unit_alias_control(
    gt: ClinicalGroundTruth,
    metric_key: str,
    value: float,
    alias_unit: str,
    canonical_unit: str,
    statement: str,
) -> None:
    """Known unit aliases normalize cleanly to canonical units; incompatible units still fail."""
    if metric_key not in gt.trend.metrics:
        _add_trend_metric(gt, metric_key, value)
    normalized = check(gt, statement, ref(metric_key, value, alias_unit))
    assert normalized.status == Status.CORRECTED
    body = normalized.verified_markdown.split("> **校验自动修正记录**", 1)[0]
    assert canonical_unit in body
    assert alias_unit not in body

    incompatible = check(gt, "局部葡萄糖 6.82 mg/dL。", ref("glucose", 6.82, "mg/dL"))
    assert incompatible.status == Status.FAILED
    assert not incompatible.layers[0].passed


def test_phase_e_time_window_conflict_control(gt: ClinicalGroundTruth) -> None:
    """Matching/alignable windows pass or correct; conflicting or invalid windows fail."""
    ok = check(gt, "近 48h 监测显示创面 pH 6.80 pH。", ref("ph", 6.80, "pH", "48h"))
    assert ok.status == Status.PASSED

    aligned = check(gt, "近 24h 监测显示创面 pH 6.80 pH。", ref("ph", 6.80, "pH", "24h"))
    assert aligned.status == Status.CORRECTED
    assert "48h" in aligned.verified_markdown.split("> **校验自动修正记录**", 1)[0]

    body_conflict = check(gt, "近 24h 监测显示创面 pH 6.80 pH。", ref("ph", 6.80, "pH", "48h"))
    assert body_conflict.status == Status.FAILED
    assert not body_conflict.layers[0].passed
    assert "时间窗" in body_conflict.layers[0].message

    invalid_meta = check(gt, "创面 pH 6.80 pH。", ref("ph", 6.80, "pH", "30min"))
    assert invalid_meta.status == Status.FAILED
    assert not invalid_meta.layers[0].passed
    assert "时间窗无效" in invalid_meta.layers[0].message


def test_phase_e_summary_unregistered_numeric_control(gt: ClinicalGroundTruth) -> None:
    """summary_md containing numbers not backed by verified claims.metric_refs must fail."""
    valid_claim = DraftClaim(
        statement="创面 pH 6.80 pH。",
        claim_type="OBSERVATION",
        metric_refs=[ref("ph", 6.80, "pH", "48h")],
    )

    # Positive control: summary only uses registered claim value
    clean = verify_clinical_draft(
        StructuredClinicalDraft(claims=[valid_claim], summary_md="创面 pH 6.80 pH。"),
        gt,
    )
    assert clean.status == Status.PASSED

    # Negative control 1: summary smuggles an unregistered metric value (ROS)
    smuggled_other = verify_clinical_draft(
        StructuredClinicalDraft(
            claims=[valid_claim],
            summary_md="创面 pH 6.80 pH，另见活性氧 ROS 188.0 μmol/L。",
        ),
        gt,
    )
    assert smuggled_other.status == Status.FAILED
    assert not smuggled_other.layers[0].passed
    assert "summary_md 包含未在已校验 claims.metric_refs 中登记" in smuggled_other.layers[0].message

    # Negative control 2: summary smuggles an unregistered value for the same metric (pH)
    smuggled_same = verify_clinical_draft(
        StructuredClinicalDraft(
            claims=[valid_claim],
            summary_md="创面 pH 6.80 pH，峰值达 7.99 pH。",
        ),
        gt,
    )
    assert smuggled_same.status == Status.FAILED
    assert not smuggled_same.layers[0].passed
    assert "summary_md 包含未在已校验 claims.metric_refs 中登记" in smuggled_same.layers[0].message


def test_p0_comma_clause_metric_stat_label_conflict_not_masked(gt: ClinicalGroundTruth) -> None:
    """Preceding metric before a comma must not mask a contradictory stat label on pH."""
    ph_spec = METRIC_REGISTRY["ph"]
    gt.trend.metrics["ph"] = MetricTrendStat(
        metric_key="ph",
        label=ph_spec.label,
        unit=ph_spec.unit,
        latest=7.06,
        mean=7.05,
        min_val=6.95,
        max_val=7.18,
        std_dev=0.04,
        slope_per_hour=0.01,
        direction="stable",
        abnormal_level="normal",
    )
    temp_ref = ref("temp", 36.5, "°C")
    ph_ref = ref("ph", 7.06, "pH")

    # 1) Comma-separated pH mislabelled as 均值 -> must FAIL
    res_bad_short = check(gt, "温度 36.5 °C，均值 7.06 pH。", temp_ref, ph_ref)
    assert res_bad_short.status == Status.FAILED
    assert not res_bad_short.layers[0].passed
    assert "统计口径表述冲突" in res_bad_short.layers[0].message
    assert "均值 7.06 pH" not in res_bad_short.verified_markdown

    # 2) Explicit metric name with contradictory stat label -> must FAIL
    res_bad_named = check(gt, "温度 36.5 °C，创面 pH 均值 7.06 pH。", temp_ref, ph_ref)
    assert res_bad_named.status == Status.FAILED
    assert not res_bad_named.layers[0].passed

    # 3) Matching stat label -> must PASS
    res_ok = check(gt, "温度 36.5 °C，最新 7.06 pH。", temp_ref, ph_ref)
    assert res_ok.status == Status.PASSED
    assert res_ok.layers[0].passed
