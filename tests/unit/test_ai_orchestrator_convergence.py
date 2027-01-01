"""Convergence tests verifying report pipeline and SSE chat share identical AI behavior."""

import json
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.models import AiMessage, User, Wound
from app.models import base as models_base
from app.services import seed_service
from app.services.ai import healing_service, orchestrator, session_store, trend_service
from app.services.ai.intent_router import ALL_CLINICAL_TASKS, IntentPlan
from app.services.seed_service import seed_demo_data_if_empty


def _parse_sse(blocks: list[str]) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []
    for block in blocks:
        if block.startswith(":"):
            continue
        event_name = ""
        data_raw = ""
        for line in block.strip().splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_raw = line.split(":", 1)[1].strip()
        if event_name:
            events.append((event_name, json.loads(data_raw)))
    return events


async def _seed_doctor_and_wound(
    db_manager: DatabaseManager,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TokenPayload, Wound]:
    fixed_now = datetime(2026, 4, 1, 12, 0, 0)
    for mod in (models_base, seed_service, trend_service, healing_service, session_store):
        if hasattr(mod, "now_mysql_naive"):
            monkeypatch.setattr(mod, "now_mysql_naive", lambda _n=fixed_now: _n)

    await seed_demo_data_if_empty(db_manager, settings)
    async with db_manager.sessionmaker() as session:
        doc_user = await session.scalar(select(User).where(User.username == "dr.lin"))
        wound = await session.scalar(select(Wound).order_by(Wound.id.asc()))
        assert doc_user is not None and wound is not None
        doctor = TokenPayload(
            doc_user.id, doc_user.username, doc_user.full_name, UserRole.DOCTOR, None
        )
        return doctor, wound


async def test_pipeline_and_sse_converge_on_fixed_input_and_evidence(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pipeline and SSE chat emit identical status, corrections, markdown, citations, and rows."""
    doctor, wound = await _seed_doctor_and_wound(db_manager, test_settings, monkeypatch)
    fixed_intent = IntentPlan(
        time_window_hours=48,
        run_trend=True,
        run_healing=True,
        run_rag=True,
        rag_keywords=["diabetic foot ulcer", "wound healing"],
        recommended_charts=["microenv_trend", "lacs_kinetics", "area_healing"],
        question_focus="general",
        requires_forecast=True,
        requested_tasks=list(ALL_CLINICAL_TASKS),
    )
    question = "请综合分析当前创面微环境、4% LACS 释药动力学与愈合趋势。"

    bundle = await orchestrator.execute_verified_pipeline(
        db_manager,
        wound=wound,
        question=question,
        current_user=doctor,
        settings=test_settings,
        intent_override=fixed_intent,
    )

    async def _fixed_route(*args: Any, **kwargs: Any) -> IntentPlan:
        return fixed_intent

    monkeypatch.setattr(orchestrator, "route_intent", _fixed_route)
    blocks = [
        chunk
        async for chunk in orchestrator.stream_verified_chat_sse(
            db_manager,
            wound=wound,
            question=question,
            current_user=doctor,
            settings=test_settings,
        )
    ]
    events = _parse_sse(blocks)
    event_names = [name for name, _ in events]
    assert event_names.index("verification") < event_names.index("verified_chunk")
    assert event_names.index("verified_chunk") < event_names.index("charts")
    assert event_names.index("charts") < event_names.index("citations")
    assert event_names[-1] == "done"

    sse_ver = next(data for name, data in events if name == "verification")
    sse_md = "".join(data["delta"] for name, data in events if name == "verified_chunk")
    sse_charts = next(data["charts"] for name, data in events if name == "charts")
    sse_citations = next(data["citations"] for name, data in events if name == "citations")
    sse_done = next(data for name, data in events if name == "done")

    pipeline_ver = bundle.verification.model_dump(mode="json")
    pipeline_ver["repair_retry_count"] = bundle.repair_retry_count

    assert sse_ver == pipeline_ver
    assert sse_md == bundle.verification.verified_markdown
    assert sse_charts == bundle.charts
    assert sse_citations == [ev.model_dump(mode="json") for ev in bundle.citations]
    assert sse_done["verification_status"] == bundle.verification.status.value
    assert sse_done["model_used"] == bundle.model_used

    async with db_manager.sessionmaker() as session:
        saved_msg = await session.scalar(
            select(AiMessage).where(AiMessage.id == sse_done["message_id"])
        )
        assert saved_msg is not None
        assert saved_msg.content == bundle.verification.verified_markdown
        assert saved_msg.verification_status == bundle.verification.status.value
        assert json.loads(saved_msg.citations_json or "[]") == sse_citations

        archived = await orchestrator.archive_report_for_message(
            db_manager,
            session,
            wound=wound,
            doctor=doctor,
            settings=test_settings,
            message_id=saved_msg.id,
        )
        assert archived.verification_status == bundle.verification.status
        assert archived.summary_md == bundle.verification.verified_markdown
        assert archived.charts == bundle.charts
        assert [c.model_dump(mode="json") for c in archived.citations] == sse_citations
        assert archived.model_used == bundle.model_used


async def test_pipeline_and_sse_converge_on_bounded_repair_fallback(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recoverable LLM draft faults trigger the same bounded repair/fallback on both paths."""
    doctor, wound = await _seed_doctor_and_wound(db_manager, test_settings, monkeypatch)
    llm_settings = test_settings.model_copy(
        update={
            "ai_api_key": "test-key",
            "ai_base_url": "https://mock.local/v1",
            "ai_model": "mock-clinical-v1",
            "ai_max_repair_retries": 1,
        }
    )
    fixed_intent = IntentPlan(
        time_window_hours=48,
        run_trend=True,
        run_healing=True,
        run_rag=True,
        rag_keywords=["diabetic foot ulcer"],
        recommended_charts=["microenv_trend"],
        question_focus="general",
        requires_forecast=False,
        requested_tasks=["microenv_interpretation"],
    )

    def _mock_bad_llm(request: httpx.Request) -> httpx.Response:
        bad_draft = {
            "claims": [
                {
                    "statement": "最新 pH 9.99 pH，提示异常。",
                    "claim_type": "OBSERVATION",
                    "metric_refs": [
                        {
                            "metric_key": "ph",
                            "value": 9.99,
                            "unit": "pH",
                            "time_window": "48h",
                            "stat_type": "latest",
                            "data_source": "SIMULATOR",
                            "model_version": None,
                        }
                    ],
                    "citation_ids": [],
                }
            ],
            "summary_md": "最新 pH 9.99 pH，提示异常。",
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(bad_draft, ensure_ascii=False)}}]},
        )

    transport = httpx.MockTransport(_mock_bad_llm)
    question = "请解读当前创面微环境 pH 数值。"

    bundle = await orchestrator.execute_verified_pipeline(
        db_manager,
        wound=wound,
        question=question,
        current_user=doctor,
        settings=llm_settings,
        intent_override=fixed_intent,
        transport=transport,
    )

    async def _fixed_route(*args: Any, **kwargs: Any) -> IntentPlan:
        return fixed_intent

    monkeypatch.setattr(orchestrator, "route_intent", _fixed_route)
    blocks = [
        chunk
        async for chunk in orchestrator.stream_verified_chat_sse(
            db_manager,
            wound=wound,
            question=question,
            current_user=doctor,
            settings=llm_settings,
            transport=transport,
        )
    ]
    events = _parse_sse(blocks)
    sse_ver = next(data for name, data in events if name == "verification")
    sse_md = "".join(data["delta"] for name, data in events if name == "verified_chunk")

    pipeline_ver = bundle.verification.model_dump(mode="json")
    pipeline_ver["repair_retry_count"] = bundle.repair_retry_count

    assert bundle.model_used == orchestrator.LOCAL_ENGINE
    assert bundle.verification.fallback_reason is not None
    assert sse_ver == pipeline_ver
    assert sse_md == bundle.verification.verified_markdown
