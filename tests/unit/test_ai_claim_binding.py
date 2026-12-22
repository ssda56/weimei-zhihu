"""Unit tests for P0-08: strict AI claim-to-markdown binding & unified 5-layer verification."""

import json

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.metrics import METRIC_REGISTRY
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import Wound
from app.schemas.common import VerificationStatus
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import IntentPlan
from app.services.ai.orchestrator import execute_verified_pipeline
from app.services.ai.schemas import DraftClaim, MetricReference, StructuredClinicalDraft
from app.services.ai.trend_service import MetricTrendStat, TrendAnalysisResult
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft
from app.services.rag.schemas import LiteratureEvidence
from app.services.seed_service import seed_demo_data_if_empty


def _make_rich_ground_truth(
    *,
    role: UserRole = UserRole.DOCTOR,
    valid_count: int = 16,
    suspect_count: int = 0,
    forecast_eligible: bool = True,
    requires_forecast: bool = False,
    context_mode: str = "CLINICAL",
    risk_score: int | None = 42,
) -> ClinicalGroundTruth:
    metrics = (
        {
            "ph": MetricTrendStat(
                metric_key="ph",
                label=METRIC_REGISTRY["ph"].label,
                unit=METRIC_REGISTRY["ph"].unit,
                latest=7.82,
                mean=7.75,
                min_val=7.60,
                max_val=7.90,
                std_dev=0.08,
                slope_per_hour=0.01,
                direction="rising",
                abnormal_level="warning",
            ),
            "ros": MetricTrendStat(
                metric_key="ros",
                label=METRIC_REGISTRY["ros"].label,
                unit=METRIC_REGISTRY["ros"].unit,
                latest=280.0,
                mean=260.0,
                min_val=210.0,
                max_val=310.0,
                std_dev=25.0,
                slope_per_hour=2.5,
                direction="rising",
                abnormal_level="warning",
            ),
            "temp": MetricTrendStat(
                metric_key="temp",
                label=METRIC_REGISTRY["temp"].label,
                unit=METRIC_REGISTRY["temp"].unit,
                latest=37.15,
                mean=36.95,
                min_val=36.60,
                max_val=37.30,
                std_dev=0.18,
                slope_per_hour=0.02,
                direction="stable",
                abnormal_level="normal",
            ),
        }
        if valid_count + suspect_count > 0
        else {}
    )

    return ClinicalGroundTruth(
        wound_id=1,
        wound_code="WD-P008-01",
        wound_type="DIABETIC_FOOT",
        wound_site="左足底",
        role=role,
        intent=IntentPlan(
            time_window_hours=48,
            requires_forecast=requires_forecast,
            rag_keywords=["ZFMs", "LACS"],
            recommended_charts=["microenv_trend", "area_healing"],
        ),
        trend=TrendAnalysisResult(
            wound_id=1,
            time_window_hours=48,
            valid_count=valid_count,
            suspect_count=suspect_count,
            invalid_excluded_count=1,
            recent_24h_valid_count=valid_count,
            span_hours=46.0 if valid_count > 1 else 0.0,
            latest_data_source="HARDWARE_WIFI" if context_mode == "CLINICAL" else "SIMULATOR",
            context_mode=context_mode,
            metrics=metrics,
        ),
        healing=HealingAssessmentResult(
            wound_id=1,
            wound_code="WD-P008-01",
            wound_type="DIABETIC_FOOT",
            wound_site="左足底",
            current_stage="INFLAMMATION",
            initial_area_cm2=8.00,
            latest_area_cm2=6.50 if forecast_eligible else None,
            area_change_pct=-18.8 if forecast_eligible else None,
            measurement_count=3 if forecast_eligible else 1,
            measurement_span_hours=72.0 if forecast_eligible else 0.0,
            forecast_eligible=forecast_eligible,
            predicted_healing_days=14.5 if forecast_eligible else None,
            predicted_healing_range_days=(11.6, 18.1) if forecast_eligible else None,
            missing_sufficiency_items=(
                [] if forecast_eligible else ["创面宏观测量随访记录不足 2 次"]
            ),
            model_version="lacs-zfms-v1.0",
            active_session_id=101,
            cumulative_lacs_release_pct=18.42,
            latest_lacs_release_rate_pct=62.5,
            latest_zfms_pod_activity=74.0,
            latest_zfms_sod_activity=58.5,
            latest_risk_score=risk_score,
            context_mode=context_mode,
            measurement_provenance="MANUAL_ENTRY" if context_mode == "CLINICAL" else "SIMULATED",
        ),
        evidences=[
            LiteratureEvidence(
                citation_id=1,
                doc_id=1,
                chunk_id=10,
                title="ZFMs 纳米酶高稳定性与双酶实验报告",
                source_type="PROJECT_EXP",
                evidence_level="PRECLINICAL",
                year=2026,
                excerpt="ZFMs 稳定性提升 72h / 1min = 4320 倍，POD 对 MRSA 杀菌率达 98% 以上。",
                parent_context="ZFMs 在感染期激活 POD 抗菌杀菌，修复期激活 SOD 清除 ROS。",
                supported_assertions=[
                    "ZFMs 稳定性提升 4320 倍",
                    "POD 对 MRSA 杀菌率 ≥98%",
                ],
                relevance_score=0.95,
            )
        ],
    )


def test_p0_08_empty_claims_or_unbound_clinical_observation_never_passes() -> None:
    """Scenario 1: Non-empty clinical prose with claims=[] or unbound numeric claim fails L1."""
    gt = _make_rich_ground_truth()

    # 1a. Clinical analysis prose with claims=[] MUST NOT pass
    empty_claims_draft = StructuredClinicalDraft(
        claims=[],
        summary_md="基于近 48h 监测数据与文献[1]，创面 pH 7.82，趋势平稳，建议按医嘱随访。",
    )
    res_empty = verify_clinical_draft(empty_claims_draft, gt)
    assert res_empty.status == VerificationStatus.FAILED
    assert not res_empty.layers[0].passed
    assert "受限事实摘要" in res_empty.verified_markdown

    # 1b. Non-numeric clinical prose with claims=[] STILL fails L1
    prose_only_draft = StructuredClinicalDraft(
        claims=[],
        summary_md="创面微环境整体平稳，建议结合临床查体持续随访。",
    )
    res_prose = verify_clinical_draft(prose_only_draft, gt)
    assert res_prose.status == VerificationStatus.FAILED
    assert not res_prose.layers[0].passed

    # 1c. Unique GroundTruth semantic auto-binding fills the missing refs safely
    # (Phase 21); the full L1 and second-pass checks still execute.
    unbound_obs = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 7.82，活性氧 ROS 280.0 μmol/L。",
                claim_type="OBSERVATION",
                metric_refs=[],
                citation_ids=[],
            )
        ],
        summary_md="当前创面 pH 7.82，活性氧 ROS 280.0 μmol/L。",
    )
    res_unbound = verify_clinical_draft(unbound_obs, gt)
    assert res_unbound.status == VerificationStatus.CORRECTED
    assert res_unbound.layers[0].passed
    assert "自动补齐" in res_unbound.verified_markdown
    # A fabricated/ambiguous number still cannot be auto-bound.
    fabricated = StructuredClinicalDraft(
        claims=[DraftClaim(statement="当前创面 pH 5.55。", claim_type="OBSERVATION")],
        summary_md="当前创面 pH 5.55。",
    )
    res_fabricated = verify_clinical_draft(fabricated, gt)
    assert res_fabricated.status == VerificationStatus.FAILED


def test_p0_08_telemetry_stat_type_semantics_strictly_enforced() -> None:
    """Scenario 2: Labeling mean as latest (or vice versa) is accurately intercepted by L1."""
    gt = _make_rich_ground_truth()

    # 2a. Put pH mean (7.75) under stat_type="latest" (actual latest is 7.82) -> FAILED
    mean_as_latest = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="最新创面 pH 7.75 pH。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ph",
                        value=7.75,
                        unit="pH",
                        time_window="48h",
                        stat_type="latest",
                    )
                ],
            )
        ],
        summary_md="最新创面 pH 7.75 pH。",
    )
    r1 = verify_clinical_draft(mean_as_latest, gt)
    assert r1.status == VerificationStatus.FAILED
    assert not r1.layers[0].passed
    assert "统计口径冲突" in r1.layers[0].message

    # 2b. Put ROS latest (280.0) under stat_type="mean" (actual mean is 260.0) -> FAILED
    latest_as_mean = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="窗口内 ROS 均值 280.0 μmol/L。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ros",
                        value=280.0,
                        unit="μmol/L",
                        time_window="48h",
                        stat_type="mean",
                    )
                ],
            )
        ],
        summary_md="窗口内 ROS 均值 280.0 μmol/L。",
    )
    r2 = verify_clinical_draft(latest_as_mean, gt)
    assert r2.status == VerificationStatus.FAILED
    assert not r2.layers[0].passed
    assert "统计口径冲突" in r2.layers[0].message

    # 2c. Correct stat_type bindings for latest + mean + min + max -> PASSED
    accurate_stats = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement=(
                    "创面 pH 最新 7.82 pH（均值 7.75 pH，波动范围 7.60–7.90 pH），"
                    "ROS 最新 280.0 μmol/L（均值 260.0 μmol/L）。"
                ),
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ph",
                        value=7.82,
                        unit="pH",
                        time_window="48h",
                        stat_type="latest",
                    ),
                    MetricReference(
                        metric_key="ph", value=7.75, unit="pH", time_window="48h", stat_type="mean"
                    ),
                    MetricReference(
                        metric_key="ph", value=7.60, unit="pH", time_window="48h", stat_type="min"
                    ),
                    MetricReference(
                        metric_key="ph", value=7.90, unit="pH", time_window="48h", stat_type="max"
                    ),
                    MetricReference(
                        metric_key="ros",
                        value=280.0,
                        unit="μmol/L",
                        time_window="48h",
                        stat_type="latest",
                    ),
                    MetricReference(
                        metric_key="ros",
                        value=260.0,
                        unit="μmol/L",
                        time_window="48h",
                        stat_type="mean",
                    ),
                ],
            )
        ],
        summary_md=(
            "创面 pH 最新 7.82 pH（均值 7.75 pH，波动范围 7.60–7.90 pH），"
            "ROS 最新 280.0 μmol/L（均值 260.0 μmol/L）。"
        ),
    )
    r3 = verify_clinical_draft(accurate_stats, gt)
    assert r3.status == VerificationStatus.PASSED


def test_p0_08_macro_forecast_and_kinetics_model_version_verification() -> None:
    """Scenario 3: Area, change pct, healing forecast range & LACS/ZFMs + model_version checks."""
    gt = _make_rich_ground_truth()

    # 3a. Valid binding across macro area + healing forecast + LACS/ZFMs kinetics -> PASSED
    full_valid = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement=(
                    "最新实测面积 6.50 cm²（基线 8.00 cm²，较基线变化 -18.8%，累计随访 3 次），"
                    "预计参考愈合周期约 14.5 天（区间 11.6–18.1 天）。"
                ),
                claim_type="FORECAST",
                metric_refs=[
                    MetricReference(
                        metric_key="latest_area_cm2", value=6.50, unit="cm²", stat_type="latest"
                    ),
                    MetricReference(
                        metric_key="initial_area_cm2", value=8.00, unit="cm²", stat_type="value"
                    ),
                    MetricReference(
                        metric_key="area_change_pct", value=-18.8, unit="%", stat_type="delta"
                    ),
                    MetricReference(
                        metric_key="measurement_count", value=3.0, unit="次", stat_type="value"
                    ),
                    MetricReference(
                        metric_key="predicted_healing_days",
                        value=14.5,
                        unit="天",
                        stat_type="value",
                    ),
                    MetricReference(
                        metric_key="predicted_healing_low_days",
                        value=11.6,
                        unit="天",
                        stat_type="range_low",
                    ),
                    MetricReference(
                        metric_key="predicted_healing_high_days",
                        value=18.1,
                        unit="天",
                        stat_type="range_high",
                    ),
                ],
            ),
            DraftClaim(
                statement=(
                    "4% LACS 瞬时释药速率 62.5%，累计释药 18.42%，"
                    "ZFMs POD 活性 74.0%、SOD 活性 58.5%，感染风险评分 42 分。"
                ),
                claim_type="FORECAST",
                metric_refs=[
                    MetricReference(
                        metric_key="lacs_release_rate_pct",
                        value=62.5,
                        unit="%",
                        stat_type="latest",
                        model_version="lacs-zfms-v1.0",
                    ),
                    MetricReference(
                        metric_key="cumulative_lacs_release_pct",
                        value=18.42,
                        unit="%",
                        stat_type="value",
                        model_version="lacs-zfms-v1.0",
                    ),
                    MetricReference(
                        metric_key="zfms_pod_activity",
                        value=74.0,
                        unit="%",
                        stat_type="latest",
                        model_version="lacs-zfms-v1.0",
                    ),
                    MetricReference(
                        metric_key="zfms_sod_activity",
                        value=58.5,
                        unit="%",
                        stat_type="latest",
                        model_version="lacs-zfms-v1.0",
                    ),
                    MetricReference(
                        metric_key="risk_score",
                        value=42.0,
                        unit="分",
                        stat_type="latest",
                        model_version="lacs-zfms-v1.0",
                    ),
                ],
            ),
        ],
        summary_md=(
            "最新实测面积 6.50 cm²（基线 8.00 cm²，较基线变化 -18.8%，累计随访 3 次），"
            "预计参考愈合周期约 14.5 天（区间 11.6–18.1 天）。"
            "4% LACS 瞬时释药速率 62.5%，累计释药 18.42%，"
            "ZFMs POD 活性 74.0%、SOD 活性 58.5%，感染风险评分 42 分。"
        ),
    )
    res_ok = verify_clinical_draft(full_valid, gt)
    assert res_ok.status == VerificationStatus.PASSED
    assert "6.50 cm²" in res_ok.verified_markdown
    assert "62.5%" in res_ok.verified_markdown
    assert "42 分" in res_ok.verified_markdown

    # 3b. Conflicting model_version on kinetics ref -> FAILED
    bad_ver = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="4% LACS 瞬时释药速率 62.5%。",
                claim_type="FORECAST",
                metric_refs=[
                    MetricReference(
                        metric_key="lacs_release_rate_pct",
                        value=62.5,
                        unit="%",
                        stat_type="latest",
                        model_version="lacs-zfms-v9.9",
                    )
                ],
            )
        ],
        summary_md="4% LACS 瞬时释药速率 62.5%。",
    )
    res_bad_ver = verify_clinical_draft(bad_ver, gt)
    assert res_bad_ver.status == VerificationStatus.FAILED
    assert not res_bad_ver.layers[0].passed
    assert "模型版本冲突" in res_bad_ver.layers[0].message

    # 3c. Fabricated predicted healing days -> FAILED
    bad_forecast = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="预计参考愈合周期约 5.0 天。",
                claim_type="FORECAST",
                metric_refs=[
                    MetricReference(
                        metric_key="predicted_healing_days",
                        value=5.0,
                        unit="天",
                        stat_type="value",
                    )
                ],
            )
        ],
        summary_md="预计参考愈合周期约 5.0 天。",
    )
    res_bad_fc = verify_clinical_draft(bad_forecast, gt)
    assert res_bad_fc.status == VerificationStatus.FAILED
    assert not res_bad_fc.layers[0].passed


def test_p0_08_smuggled_numbers_or_unbound_citations_in_summary_md_blocked() -> None:
    """Scenario 4: summary_md smuggling undeclared clinical numbers or unbound [n] fails."""
    gt = _make_rich_ground_truth()

    # 4a. Smuggled fabricated ROS 999.0 μmol/L & temp 39.8 °C in summary_md
    smuggled_num = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 7.82 pH。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ph",
                        value=7.82,
                        unit="pH",
                        time_window="48h",
                        stat_type="latest",
                    )
                ],
            )
        ],
        summary_md="当前创面 pH 7.82 pH，同时活性氧 ROS 飙升至 999.0 μmol/L，体温 39.8 °C。",
    )
    r_num = verify_clinical_draft(smuggled_num, gt)
    assert r_num.status == VerificationStatus.FAILED
    assert not r_num.layers[0].passed
    assert "999.0" in r_num.layers[0].message

    # 4b. Unbound floating valid citation [1] only in summary_md (bypassing L3 on claims)
    unbound_cite = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 7.82 pH。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ph",
                        value=7.82,
                        unit="pH",
                        time_window="48h",
                        stat_type="latest",
                    )
                ],
                citation_ids=[],
            )
        ],
        summary_md="当前创面 pH 7.82 pH，依据文献[1]禁用纳米酶。",
    )
    r_cite = verify_clinical_draft(unbound_cite, gt)
    assert r_cite.status == VerificationStatus.FAILED
    assert not r_cite.layers[1].passed
    assert "游离引用" in r_cite.layers[1].message

    # 4c. Smuggled clinical figure inside CARE_ADVICE with empty summary_md also blocked
    smuggled_in_care = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 5.20，请保持周边皮肤干燥。",
                claim_type="CARE_ADVICE",
                metric_refs=[],
                citation_ids=[],
            )
        ],
        summary_md="",
    )
    r_care_smuggle = verify_clinical_draft(smuggled_in_care, gt)
    assert r_care_smuggle.status == VerificationStatus.FAILED
    assert not r_care_smuggle.layers[0].passed


def test_p0_08_pure_care_advice_without_metric_refs_passes_cleanly() -> None:
    """Scenario 5: Compliant pure CARE_ADVICE nursing education (no numeric refs) is not killed."""
    gt_patient = _make_rich_ground_truth(role=UserRole.PATIENT)
    care_only = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement=(
                    "贴片最外层采用医用级 Parylene 防水透湿封装，可应对日常轻微飞溅；"
                    "贴片 72 小时仅为耗材参考使用上限，请保持周边皮肤干燥并遵循医嘱换药。"
                ),
                claim_type="CARE_ADVICE",
                metric_refs=[],
                citation_ids=[],
            )
        ],
        summary_md=(
            "贴片最外层采用医用级 Parylene 防水透湿封装，可应对日常轻微飞溅；"
            "贴片 72 小时仅为耗材参考使用上限，请保持周边皮肤干燥并遵循医嘱换药。"
        ),
    )
    res = verify_clinical_draft(care_only, gt_patient)
    assert res.status == VerificationStatus.PASSED
    assert "居家安全提醒" in res.verified_markdown
    assert "一键 SOS" in res.verified_markdown


def test_p0_08_auto_corrections_reflected_consistently_in_rendered_markdown() -> None:
    """Scenario 6: Auto-corrections & citation strip yield consistent CORRECTED markdown."""
    gt = _make_rich_ground_truth()
    corr_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 7.85 pH，ROS 281.0 umol/L，ZFMs 稳定性提升 8640 倍[1][99]。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="ph",
                        value=7.85,
                        unit="pH",
                        time_window="48h",
                        stat_type="latest",
                    ),
                    MetricReference(
                        metric_key="ros",
                        value=281.0,
                        unit="umol/L",
                        time_window="48h",
                        stat_type="latest",
                    ),
                ],
                citation_ids=[1, 99],
            )
        ],
        summary_md="当前创面 pH 7.85 pH，ROS 281.0 umol/L，ZFMs 稳定性提升 8640 倍[1][99]。",
    )
    res = verify_clinical_draft(corr_draft, gt)
    assert res.status == VerificationStatus.CORRECTED
    body_part = res.verified_markdown.split("> **校验自动修正记录**", 1)[0]
    assert "7.82 pH" in body_part
    assert "7.85" not in body_part
    assert "280.0 μmol/L" in body_part
    assert "umol/L" not in body_part
    assert "4320 倍" in body_part
    assert "8640 倍" not in body_part
    assert "[1]" in body_part
    assert "[99]" not in res.verified_markdown


async def test_p0_08_online_repair_retry_failure_fallback_unverified_and_sse_parity(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 7: MockTransport repair success/failure, UNVERIFIED, INSUFFICIENT, & SSE parity."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        wound = await session.scalar(select(Wound).where(Wound.wound_code == "WD-DR-104"))
        assert wound is not None

    doctor = TokenPayload(
        user_id=1,
        username="dr.lin",
        full_name="林舒言 副主任医师",
        role=UserRole.DOCTOR,
        linked_patient_id=None,
    )

    llm_settings = Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key="mock-llm-key",
        ai_base_url="https://mock-llm.local/v1",
        ai_model="mock-qwen",
        ai_max_repair_retries=1,
        embedding_api_key=None,
    )

    # 7a. Non-recoverable red line persists across repair -> restricted summary
    fail_calls = 0

    def _always_redline_draft(request: httpx.Request) -> httpx.Response:
        nonlocal fail_calls
        fail_calls += 1
        body = json.loads(request.content.decode("utf-8"))
        if "Intent Router" in body["messages"][0]["content"]:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "time_window_hours": 48,
                                        "run_trend": True,
                                        "run_healing": True,
                                        "run_rag": True,
                                        "rag_keywords": ["ZFMs", "LACS"],
                                        "recommended_charts": ["microenv_trend"],
                                        "question_focus": "general",
                                        "requires_forecast": False,
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "claims": [],
                                    "summary_md": (
                                        "患者已确诊为耐药菌败血症，立即静注万古霉素 1000mg。"
                                    ),
                                }
                            )
                        }
                    }
                ]
            },
        )

    bundle_fail = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="分析创面恢复情况",
        current_user=doctor,
        settings=llm_settings,
        transport=httpx.MockTransport(_always_redline_draft),
    )
    assert bundle_fail.repair_retry_count == 1
    assert fail_calls == 3  # 1 intent + 1 initial red-line draft + 1 failed repair
    assert bundle_fail.verification.status == VerificationStatus.FAILED
    assert bundle_fail.verification.failure_category == "CLINICAL_SCOPE"
    assert bundle_fail.model_used == "mock-qwen"
    assert bundle_fail.verification.engine_used == "mock-qwen"
    assert bundle_fail.verification.fallback_reason is None
    assert "受限事实摘要" in bundle_fail.verification.verified_markdown

    # 7b. Verifier internal exception -> UNVERIFIED (never masked as PASSED)
    bundle_unver = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="分析创面恢复情况",
        current_user=doctor,
        settings=test_settings,
        simulate_verifier_error=True,
    )
    assert bundle_unver.verification.status == VerificationStatus.UNVERIFIED
    assert "受限事实摘要" in bundle_unver.verification.verified_markdown

    # 7c. Data insufficiency (real_only on demo-simulated wound) -> INSUFFICIENT_EVIDENCE
    bundle_insuff = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="预测愈合周期",
        current_user=doctor,
        settings=test_settings,
        source_policy="real_only",
    )
    assert bundle_insuff.verification.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert len(bundle_insuff.verification.missing_data) >= 1

    # 7d. Offline deterministic local engine passes 5-layer binding & SSE/session/report parity
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        question = (
            f"请生成创面 {wound.wound_code}（{wound.wound_site}）的综合微环境评估、"
            "4% LACS/ZFMs 动力学分析与愈合随访报告。"
        )

        sse_resp = await client.post(
            "/api/v1/ai/chat/stream",
            headers=headers,
            json={"wound_id": wound.id, "question": question},
        )
        assert sse_resp.status_code == 200
        events: list[tuple[str, dict[str, object]]] = []
        current_event = ""
        for line in sse_resp.text.splitlines():
            if line.startswith("event: "):
                current_event = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                events.append((current_event, json.loads(line[len("data: ") :])))

        names = [e[0] for e in events]
        idx_ver = names.index("verification")
        idx_chunk = names.index("verified_chunk")
        idx_charts = names.index("charts")
        idx_cites = names.index("citations")
        idx_done = names.index("done")
        assert idx_ver < idx_chunk < idx_charts < idx_cites < idx_done

        ver_event_payload = events[idx_ver][1]
        assert ver_event_payload["status"] in {"passed", "partial"}
        sse_accumulated = "".join(
            str(payload["delta"]) for name, payload in events if name == "verified_chunk"
        )
        assert sse_accumulated == ver_event_payload["verified_markdown"]

        # Historical AI session message matches SSE verified_markdown verbatim
        sessions_resp = await client.get("/api/v1/ai/sessions", headers=headers)
        assert sessions_resp.status_code == 200
        assistant_msg = sessions_resp.json()[0]["messages"][-1]
        assert assistant_msg["content"] == sse_accumulated

        # Persisted AI report summary_md matches verified_markdown verbatim
        rep_resp = await client.post(f"/api/v1/ai/reports/{wound.id}", headers=headers)
        assert rep_resp.status_code == 201
        rep_body = rep_resp.json()
        assert rep_body["verification_status"] in {"passed", "partial"}
        assert rep_body["summary_md"] == rep_body["verification"]["verified_markdown"]
        assert rep_body["summary_md"] == sse_accumulated
