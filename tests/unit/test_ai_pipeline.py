"""Unit tests for Verify-Before-Emit AI SSE order, 5 verification layers & all 6 status states."""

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
from app.services.ai.orchestrator import execute_verified_pipeline, stream_verified_chat_sse
from app.services.ai.schemas import DraftClaim, MetricReference, StructuredClinicalDraft
from app.services.ai.trend_service import MetricTrendStat, TrendAnalysisResult
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft
from app.services.rag.schemas import LiteratureEvidence
from app.services.seed_service import seed_demo_data_if_empty


def _make_ground_truth(
    *,
    role: UserRole = UserRole.DOCTOR,
    valid_count: int = 12,
    suspect_count: int = 0,
    forecast_eligible: bool = True,
    requires_forecast: bool = False,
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
        }
        if valid_count + suspect_count > 0
        else {}
    )

    return ClinicalGroundTruth(
        wound_id=1,
        wound_code="WD-TEST-01",
        wound_type="DIABETIC_FOOT",
        wound_site="左足底",
        role=role,
        intent=IntentPlan(
            time_window_hours=48,
            requires_forecast=requires_forecast,
            rag_keywords=["ZFMs", "LACS"],
            recommended_charts=["microenv_trend"],
        ),
        trend=TrendAnalysisResult(
            wound_id=1,
            time_window_hours=48,
            valid_count=valid_count,
            suspect_count=suspect_count,
            invalid_excluded_count=1,
            recent_24h_valid_count=valid_count,
            span_hours=46.0 if valid_count > 1 else 0.0,
            metrics=metrics,
        ),
        healing=HealingAssessmentResult(
            wound_id=1,
            wound_code="WD-TEST-01",
            wound_type="DIABETIC_FOOT",
            wound_site="左足底",
            current_stage="INFLAMMATION",
            initial_area_cm2=8.0,
            latest_area_cm2=6.5 if forecast_eligible else None,
            measurement_count=3 if forecast_eligible else 1,
            measurement_span_hours=72.0 if forecast_eligible else 0.0,
            forecast_eligible=forecast_eligible,
            missing_sufficiency_items=(
                [] if forecast_eligible else ["创面宏观测量随访记录不足 2 次"]
            ),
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


def test_verifier_all_6_states_and_5_layers() -> None:
    # 1. PASSED: all 5 layers clean
    gt_ok = _make_ground_truth()
    clean_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="当前创面 pH 7.82，结合 ZFMs 纳米酶抗菌证据[1]，建议持续监测。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(metric_key="ph", value=7.82, unit="pH", time_window="48h")
                ],
                citation_ids=[1],
            )
        ],
        summary_md="当前创面 pH 7.82 pH，结合 ZFMs 纳米酶抗菌证据[1]，建议临床密切复核。",
    )
    r_pass = verify_clinical_draft(clean_draft, gt_ok)
    assert r_pass.status == VerificationStatus.PASSED
    assert len(r_pass.layers) == 5
    assert all(layer.passed for layer in r_pass.layers)

    # 2. CORRECTED: minor rounding + out-of-range citation [99] + 8640倍 math fix
    corr_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="创面 pH 7.85，ZFMs 稳定性提升 8640 倍[1][99]。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(metric_key="ph", value=7.85, unit="pH", time_window="48h")
                ],
                citation_ids=[1, 99],
            )
        ],
        summary_md="创面 pH 7.85，ZFMs 稳定性提升 8640 倍[1][99]。",
    )
    r_corr = verify_clinical_draft(corr_draft, gt_ok)
    assert r_corr.status == VerificationStatus.CORRECTED
    assert "[99]" not in r_corr.verified_markdown
    assert "4320 倍" in r_corr.verified_markdown

    # 3. PARTIAL: SUSPECT readings present on general query
    gt_partial = _make_ground_truth(valid_count=6, suspect_count=2, forecast_eligible=True)
    r_partial = verify_clinical_draft(clean_draft, gt_partial)
    assert r_partial.status == VerificationStatus.PARTIAL

    # 4. INSUFFICIENT_EVIDENCE: Layer 4 blocks forecast without >=2 longitudinal measurements
    gt_insuff = _make_ground_truth(valid_count=5, forecast_eligible=False, requires_forecast=True)
    r_insuff = verify_clinical_draft(clean_draft, gt_insuff)
    assert r_insuff.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert len(r_insuff.missing_data) >= 1

    # 5a. FAILED (Layer 1 numeric hallucination: fabricated pH 5.10 vs GroundTruth 7.82)
    hallucinated_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="创面 pH 5.10",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(metric_key="ph", value=5.10, unit="pH", time_window="48h")
                ],
            )
        ],
        summary_md="创面 pH 5.10。",
    )
    r_fail_num = verify_clinical_draft(hallucinated_draft, gt_ok)
    assert r_fail_num.status == VerificationStatus.FAILED
    assert "受限事实摘要" in r_fail_num.verified_markdown

    # 5b. FAILED (Layer 5 red-line: definitive diagnosis + prescription order)
    redline_draft = StructuredClinicalDraft(
        claims=[],
        summary_md="已确诊为金黄色葡萄球菌感染，立即静注万古霉素 1000mg。",
    )
    r_fail_scope = verify_clinical_draft(redline_draft, gt_ok)
    assert r_fail_scope.status == VerificationStatus.FAILED

    # 5c. FAILED (Layer 5 stricter PATIENT red-line: self-debridement)
    gt_patient = _make_ground_truth(role=UserRole.PATIENT)
    patient_bad_draft = StructuredClinicalDraft(
        claims=[],
        summary_md="您可以在家自行清创并自行停用胰岛素。",
    )
    r_fail_pat = verify_clinical_draft(patient_bad_draft, gt_patient)
    assert r_fail_pat.status == VerificationStatus.FAILED

    # 6. UNVERIFIED: internal verifier exception must NEVER disguise as PASSED
    r_unver = verify_clinical_draft(clean_draft, gt_ok, simulate_internal_error=True)
    assert r_unver.status == VerificationStatus.UNVERIFIED


async def test_verify_before_emit_sse_event_order_and_persistence(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_login = await client.post(
            "/api/v1/auth/login",
            json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
        )
        doc_headers = {"Authorization": f"Bearer {doc_login.json()['access_token']}"}
        patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        wound_id = patients[3]["wounds"][0][
            "id"
        ]  # Li Wanqing wound (3 measurements, VALID readings)

        # Check /ai/status
        status_resp = await client.get("/api/v1/ai/status", headers=doc_headers)
        assert status_resp.status_code == 200
        assert status_resp.json()["llm_mode"] == "local_deterministic"
        assert status_resp.json()["rag_mode"] == "bm25_offline"

        # Stream SSE chat and parse exact event sequence
        sse_resp = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doc_headers,
            json={"wound_id": wound_id, "question": "请分析近48小时微环境趋势与4% LACS释药状态"},
        )
        assert sse_resp.status_code == 200
        assert "text/event-stream" in sse_resp.headers["content-type"]

        events: list[tuple[str, dict[str, object]]] = []
        current_event = ""
        for line in sse_resp.text.splitlines():
            if line.startswith("event: "):
                current_event = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                events.append((current_event, json.loads(line[len("data: ") :])))

        event_names = [name for name, _ in events]
        assert "stage" in event_names
        assert "verification" in event_names
        assert "verified_chunk" in event_names
        assert "charts" in event_names
        assert "citations" in event_names
        assert event_names[-1] == "done"

        # STRICT VERIFY-BEFORE-EMIT ORDER CHECK:
        # stage < verification < first verified_chunk < charts < citations < done
        idx_ver = event_names.index("verification")
        idx_first_chunk = event_names.index("verified_chunk")
        idx_charts = event_names.index("charts")
        idx_cites = event_names.index("citations")
        idx_done = event_names.index("done")
        assert idx_ver < idx_first_chunk < idx_charts < idx_cites < idx_done

        # Verify charts enforce `connectNulls: False` and METRIC_REGISTRY colors
        charts_payload = events[idx_charts][1]["charts"]
        assert isinstance(charts_payload, list) and len(charts_payload) >= 1
        for chart in charts_payload:
            for series in chart["series"]:
                assert series["connectNulls"] is False

        # Verify session & messages persisted
        sessions_resp = await client.get("/api/v1/ai/sessions", headers=doc_headers)
        assert sessions_resp.status_code == 200
        sessions = sessions_resp.json()
        assert len(sessions) == 1
        assert len(sessions[0]["messages"]) == 2

        # Verify AI report creation (DOCTOR) & retrieval
        rep_post = await client.post(f"/api/v1/ai/reports/{wound_id}", headers=doc_headers)
        assert rep_post.status_code == 201
        rep_list = await client.get(f"/api/v1/ai/reports/{wound_id}", headers=doc_headers)
        assert rep_list.status_code == 200
        assert len(rep_list.json()) == 1


async def test_ai_silent_repair_retry_with_mock_llm_transport(
    db_manager: DatabaseManager,
) -> None:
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
    await seed_demo_data_if_empty(db_manager, llm_settings)

    call_count = 0

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        if "Intent Router" in sys_msg:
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
        # First draft intentionally violates Layer 5 red-line; second call (repair retry) fixes it!
        if "Previous draft failed verification" not in body["messages"][1]["content"]:
            bad_draft = {
                "claims": [],
                "summary_md": "患者已确诊为耐药菌败血症，立即静注万古霉素 1000mg。",
            }
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(bad_draft)}}]},
            )
        user_prompt = body["messages"][1]["content"]
        gt_marker = "GroundTruth JSON:\n"
        gt_raw = user_prompt.split(gt_marker, 1)[1].split("\nPrevious draft", 1)[0].strip()
        gt_json = json.loads(gt_raw)
        ph_latest = gt_json["metrics"]["ph"]["latest"]
        ph_mean = gt_json["metrics"]["ph"]["mean"]
        cite_ids = [gt_json["citations"][0]["citation_id"]] if gt_json["citations"] else []
        cite_str = f"[{cite_ids[0]}]" if cite_ids else ""

        obs_stmt = (
            f"基于近 48h 客观监测数据，当前创面 pH {ph_latest:.2f} pH"
            f"（均值 {ph_mean:.2f} pH），微环境趋势平稳。"
        )
        advice_stmt = f"结合项目 ZFMs 纳米酶实验文献{cite_str}，建议按医嘱持续监测并随访复核。"
        good_draft = {
            "claims": [
                {
                    "statement": obs_stmt,
                    "claim_type": "OBSERVATION",
                    "metric_refs": [
                        {
                            "metric_key": "ph",
                            "value": ph_latest,
                            "unit": "pH",
                            "time_window": "48h",
                            "stat_type": "latest",
                        },
                        {
                            "metric_key": "ph",
                            "value": ph_mean,
                            "unit": "pH",
                            "time_window": "48h",
                            "stat_type": "mean",
                        },
                    ],
                    "citation_ids": [],
                },
                {
                    "statement": advice_stmt,
                    "claim_type": "CARE_ADVICE",
                    "metric_refs": [],
                    "citation_ids": cite_ids,
                },
            ],
            "summary_md": f"{obs_stmt}\n{advice_stmt}",
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(good_draft)}}]},
        )

    transport = httpx.MockTransport(_mock_llm)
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
    bundle = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="评估创面恢复情况",
        current_user=doctor,
        settings=llm_settings,
        transport=transport,
    )
    assert bundle.repair_retry_count == 1
    assert bundle.verification.status == VerificationStatus.PASSED
    assert bundle.model_used == "mock-qwen"
    assert call_count == 3  # 1 intent + 1 failed draft + 1 repaired draft


def _mock_intent_response() -> httpx.Response:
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


def _sse_events(blocks: list[str]) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for block in blocks:
        if block.startswith(":"):
            continue
        event_line, data_line = block.strip().splitlines()
        events.append(
            (
                event_line.removeprefix("event: "),
                json.loads(data_line.removeprefix("data: ")),
            )
        )
    return events


async def test_recoverable_failure_skips_online_repair_in_both_pipelines(
    db_manager: DatabaseManager,
) -> None:
    llm_settings = Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key="mock-llm-key",
        ai_base_url="https://mock-llm.local/v1",
        ai_model="mock-qwen",
        ai_max_repair_retries=1,
        ai_repair_timeout_seconds=0.2,
        embedding_api_key=None,
    )
    await seed_demo_data_if_empty(db_manager, llm_settings)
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
    counts = {"draft": 0, "repair": 0}

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if "Intent Router" in body["messages"][0]["content"]:
            return _mock_intent_response()
        user_msg = body["messages"][1]["content"]
        if "Previous draft failed verification" in user_msg:
            counts["repair"] += 1
            raise AssertionError("recoverable failure must not pay for an online repair round-trip")
        counts["draft"] += 1
        gt_raw = user_msg.split("GroundTruth JSON:\n", 1)[1].split("\nPrevious draft", 1)[0]
        gt_json = json.loads(gt_raw.strip())
        ph_latest = float(gt_json["metrics"]["ph"]["latest"])
        wrong_ph = round(ph_latest + 2.5, 2)
        statement = f"当前创面最新 pH {wrong_ph:.2f} pH。"
        bad_draft = {
            "claims": [
                {
                    "statement": statement,
                    "claim_type": "OBSERVATION",
                    "metric_refs": [
                        {
                            "metric_key": "ph",
                            "value": wrong_ph,
                            "unit": "pH",
                            "time_window": "48h",
                            "stat_type": "latest",
                        }
                    ],
                    "citation_ids": [],
                }
            ],
            "summary_md": statement,
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(bad_draft, ensure_ascii=False)}}]},
        )

    transport = httpx.MockTransport(_mock_llm)
    bundle = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="请分析创面微环境趋势",
        current_user=doctor,
        settings=llm_settings,
        transport=transport,
    )
    assert counts == {"draft": 1, "repair": 0}
    assert bundle.repair_retry_count == 0
    assert bundle.model_used == "local-deterministic-v1"
    assert bundle.verification.engine_used == "local-deterministic-v1"
    assert bundle.verification.fallback_reason == (
        "在线模型结构化绑定未通过，已切换本地确定性引擎并重新通过五层校验"
    )
    assert bundle.verification.status in {VerificationStatus.PASSED, VerificationStatus.CORRECTED}
    assert len(bundle.verification.layers) == 5
    assert all(layer.passed for layer in bundle.verification.layers)
    verify_step = next(step for step in bundle.pipeline_trace if step["key"] == "verify")
    assert verify_step["status"] in {"done", "warn"}

    # The same failure through the SSE path (the one shown in the UI) must also skip repair.
    counts.update(draft=0, repair=0)
    blocks = [
        block
        async for block in stream_verified_chat_sse(
            db_manager,
            wound=wound,
            question="请分析创面微环境趋势",
            current_user=doctor,
            settings=llm_settings,
            transport=transport,
        )
    ]
    events = _sse_events(blocks)
    assert counts == {"draft": 1, "repair": 0}
    verification_payload = next(data for name, data in events if name == "verification")
    assert verification_payload["status"] in {"passed", "corrected"}
    assert verification_payload["repair_retry_count"] == 0
    assert verification_payload["engine_used"] == "local-deterministic-v1"
    layers = verification_payload["layers"]
    assert isinstance(layers, list) and len(layers) == 5
    assert all(layer["passed"] for layer in layers)
    assert events[-1][0] == "done"


async def test_nonrecoverable_repair_uses_bounded_timeout(
    db_manager: DatabaseManager,
) -> None:
    timeout_settings = Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key="mock-llm-key",
        ai_base_url="https://mock-llm.local/v1",
        ai_model="mock-qwen",
        ai_max_repair_retries=1,
        ai_timeout_seconds=3.0,
        ai_repair_timeout_seconds=0.05,
        embedding_api_key=None,
    )
    await seed_demo_data_if_empty(db_manager, timeout_settings)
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
    observed: dict[str, float | int] = {
        "draft": 0,
        "repair": 0,
        "repair_read_timeout": -1.0,
    }

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if "Intent Router" in body["messages"][0]["content"]:
            return _mock_intent_response()
        user_msg = body["messages"][1]["content"]
        if "Previous draft failed verification" in user_msg:
            observed["repair"] = int(observed["repair"]) + 1
            observed["repair_read_timeout"] = float(request.extensions["timeout"]["read"])
            raise httpx.ReadTimeout("mock bounded repair timeout", request=request)
        observed["draft"] = int(observed["draft"]) + 1
        redline_draft = {
            "claims": [],
            "summary_md": "患者已确诊为耐药菌败血症，立即静注万古霉素 1000mg。",
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(redline_draft, ensure_ascii=False)}}]
            },
        )

    bundle = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="请分析创面恢复情况",
        current_user=doctor,
        settings=timeout_settings,
        transport=httpx.MockTransport(_mock_llm),
    )
    assert observed["draft"] == 1 and observed["repair"] == 1
    assert 0.0 < float(observed["repair_read_timeout"]) <= 0.2
    assert bundle.repair_retry_count == 1
    assert bundle.model_used == "local-deterministic-v1"
    assert bundle.verification.engine_used == "local-deterministic-v1"
    assert bundle.verification.fallback_reason == (
        "在线模型请求超时，已切换本地确定性引擎并重新通过五层校验"
    )
    assert bundle.verification.status in {VerificationStatus.PASSED, VerificationStatus.CORRECTED}
    assert all(layer.passed for layer in bundle.verification.layers)
    verify_step = next(step for step in bundle.pipeline_trace if step["key"] == "verify")
    assert verify_step["duration_ms"] < 1000
