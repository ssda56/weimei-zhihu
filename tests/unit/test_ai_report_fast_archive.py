"""Fast formal-report archival from same-run verified snapshots."""

import asyncio
import json
import time
from datetime import datetime
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import UserRole
from app.main import create_app
from app.models import AiMessage, AiReport, AiSession, User, Wound
from app.schemas.common import VerificationStatus
from app.services.ai import orchestrator
from app.services.ai.intent_router import ALL_CLINICAL_TASKS, route_intent
from app.services.ai.schemas import (
    ReportArchiveSnapshot,
    ReportRiskScoreMeta,
    VerificationResult,
)
from app.services.seed_service import seed_demo_data_if_empty


async def _login(client: AsyncClient, username: str = "dr.lin") -> dict[str, str]:
    password = "WeimeiDoctor#2026" if username == "dr.lin" else "WeimeiPatient#2026"
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _seed_context(
    db_manager: DatabaseManager, test_settings: Settings
) -> tuple[int, int, int, int]:
    """Return `(doctor_id, patient_id, wound_a_id, wound_b_id)`."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        doctor = await session.scalar(select(User).where(User.username == "dr.lin"))
        patient = await session.scalar(select(User).where(User.username == "patient.li"))
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        assert doctor is not None and patient is not None and len(wounds) >= 2
        return doctor.id, patient.id, wounds[0].id, wounds[1].id


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ").strip()
        elif line.startswith("data: "):
            events.append((name, json.loads(line.removeprefix("data: "))))
    return events


async def _chat(
    client: AsyncClient, headers: dict[str, str], wound_id: int, question: str
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/ai/chat/stream",
        headers=headers,
        json={"wound_id": wound_id, "question": question},
    )
    assert response.status_code == 200, response.text
    return next(data for name, data in _parse_sse(response.text) if name == "done")


def _snapshot() -> dict[str, Any]:
    return ReportArchiveSnapshot(
        wound_stage="PROLIFERATION",
        infection_risk_score=0,
        predicted_healing_days=9.5,
        lacs_release_advice="继续观察局部微环境并规范换药",
        risk_score_meta=ReportRiskScoreMeta(
            model_version="lacs-zfms-v1.0",
            assessed_at=datetime(2026, 12, 20, 10, 30, 0),
            session_id=7,
            unavailable_reason=None,
        ),
    ).model_dump(mode="json")


async def _create_message(
    db_manager: DatabaseManager,
    *,
    user_id: int,
    wound_id: int,
    role: str = "assistant",
    status: str = "passed",
    with_snapshot: bool = True,
    content: str = "已校验的会话回答",
    title: str = "归档测试会话",
) -> tuple[int, int]:
    async with db_manager.sessionmaker() as session:
        ai_session = AiSession(user_id=user_id, wound_id=wound_id, title=title)
        session.add(ai_session)
        await session.flush()
        verification: dict[str, Any] = {
            "status": status,
            "label": "ok",
            "layers": [],
            "missing_data": [],
            "verified_markdown": content,
        }
        if with_snapshot:
            verification["report_archive"] = _snapshot()
        message = AiMessage(
            ai_session_id=ai_session.id,
            role=role,
            content=content,
            verification_status=status,
            verification_json=json.dumps(verification, ensure_ascii=False),
            model_used="test-model",
        )
        session.add(message)
        await session.flush()
        ids = (message.id, ai_session.id)
        await session.commit()
        return ids


async def test_complete_verified_answer_archives_from_snapshot_without_rerunning_pipeline(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, wound_id, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client)
        done = await _chat(client, doctor, wound_id, "生成完整结构化 AI 临床诊断报告")
        message_id = int(done["message_id"])
        ai_session_id = int(done["ai_session_id"])
        assert done["verification_status"] in {"passed", "partial", "corrected"}

        async with db_manager.sessionmaker() as session:
            stored = await session.get(AiMessage, message_id)
            assert stored is not None and stored.role == "assistant"
            stored_verification = json.loads(stored.verification_json)
            snapshot = stored_verification["report_archive"]
            original_content = stored.content
            original_charts = json.loads(stored.charts_json)
            original_citations = json.loads(stored.citations_json)
            original_status = stored.verification_status
            # Changing the wound later must not rewrite the same-run archived values.
            wound = await session.get(Wound, wound_id)
            assert wound is not None
            old_stage = snapshot["wound_stage"]
            changed_stage = "PROLIFERATION" if old_stage != "PROLIFERATION" else "INFLAMMATION"
            wound.current_stage = changed_stage
            await session.commit()

        async def forbidden_pipeline(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("report archive must not rerun LLM/RAG pipeline")

        monkeypatch.setattr(orchestrator, "execute_verified_pipeline", forbidden_pipeline)
        started = time.perf_counter()
        response = await client.post(
            f"/api/v1/ai/reports/{wound_id}/archive",
            headers=doctor,
            json={"message_id": message_id},
        )
        elapsed = time.perf_counter() - started
        assert response.status_code == 201, response.text
        assert elapsed < 2.0
        report = response.json()
        assert report["summary_md"] == original_content
        assert report["charts"] == original_charts
        assert report["citations"] == original_citations
        assert report["verification_status"] == original_status
        assert report["wound_stage"] == snapshot["wound_stage"]
        assert report["wound_stage"] != changed_stage
        assert report["infection_risk_score"] == snapshot["infection_risk_score"]
        assert report["predicted_healing_days"] == snapshot["predicted_healing_days"]
        assert report["lacs_release_advice"] == snapshot["lacs_release_advice"]
        assert report["risk_score_model_version"] == snapshot["risk_score_meta"]["model_version"]
        assert report["risk_score_unavailable_reason"] is None
        assert report["verification"]["verified_markdown"] == original_content
        assert report["verification"]["risk_score_meta"] == snapshot["risk_score_meta"]
        assert report["verification"]["source_ai_message_id"] == message_id
        assert report["verification"]["source_ai_session_id"] == ai_session_id
        assert "report_archive" not in report["verification"]

        # Retrying the same visible action is idempotent and does not create a second report.
        repeat = await client.post(
            f"/api/v1/ai/reports/{wound_id}/archive",
            headers=doctor,
            json={"message_id": message_id},
        )
        assert repeat.status_code == 201, repeat.text
        assert repeat.json()["id"] == report["id"]
        listed = await client.get(f"/api/v1/ai/reports/{wound_id}", headers=doctor)
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [report["id"]]
        async with db_manager.sessionmaker() as session:
            count = await session.scalar(
                select(func.count(AiReport.id)).where(AiReport.wound_id == wound_id)
            )
            assert count == 1


async def test_targeted_answer_prepares_complete_verified_report_and_archives_fast(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, wound_id, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client)
        done = await _chat(client, doctor, wound_id, "评估近 24h 感染风险趋势与关键微环境拐点")
        message_id = int(done["message_id"])
        assert done["verification_status"] in {"passed", "partial", "corrected"}
        async with db_manager.sessionmaker() as session:
            stored = await session.get(AiMessage, message_id)
            assert stored is not None
            verification = json.loads(stored.verification_json)
            snapshot = verification["report_archive"]
            assert snapshot["version"] == 2
            prepared = snapshot["prepared_report"]
            original_content = stored.content
        assert prepared["summary_md"] != original_content
        assert "微环境与监测观测" in prepared["summary_md"]
        assert "动力学推演与愈合随访评估" in prepared["summary_md"]
        assert prepared["verification"]["status"] in {"passed", "partial", "corrected"}
        assert prepared["verification"]["verified_markdown"] == prepared["summary_md"]
        assert {check["task_key"] for check in prepared["verification"]["task_checks"]} == set(
            ALL_CLINICAL_TASKS
        )
        assert prepared["model_used"] == "local-deterministic-v1"
        assert prepared["citations"]
        assert {"microenv_trend", "lacs_kinetics", "area_healing"}.issubset(
            {chart["chart_type"] for chart in prepared["charts"]}
        )

        # Internal archival payloads stay out of normal chat-history responses.
        history = await client.get(f"/api/v1/ai/sessions?wound_id={wound_id}", headers=doctor)
        assert history.status_code == 200
        assistant = next(
            msg for row in history.json() for msg in row["messages"] if msg["id"] == message_id
        )
        assert "report_archive" not in assistant["verification"]

        async def forbidden_pipeline(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("prepared formal report archive must not rerun LLM/RAG pipeline")

        monkeypatch.setattr(orchestrator, "execute_verified_pipeline", forbidden_pipeline)
        started = time.perf_counter()
        response = await client.post(
            f"/api/v1/ai/reports/{wound_id}/archive",
            headers=doctor,
            json={"message_id": message_id},
        )
        elapsed = time.perf_counter() - started
        assert response.status_code == 201, response.text
        assert elapsed < 2.0
        report = response.json()
        assert report["summary_md"] == prepared["summary_md"]
        assert report["charts"] == prepared["charts"]
        assert report["citations"] == prepared["citations"]
        assert report["model_used"] == "local-deterministic-v1"
        assert report["verification_status"] == prepared["verification"]["status"]
        assert report["verification"]["verified_markdown"] == prepared["summary_md"]
        assert report["verification"]["engine_used"] == "local-deterministic-v1"
        assert report["verification"]["source_ai_message_id"] == message_id
        assert "report_archive" not in report["verification"]
        async with db_manager.sessionmaker() as session:
            assert (await session.scalar(select(func.count(AiReport.id)))) == 1


async def test_fast_archive_enforces_ownership_and_regenerates_legacy_locally(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doctor_id, patient_id, wound_a, wound_b = await _seed_context(db_manager, test_settings)
    valid_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_a, content="可归档的有效回答"
    )
    patient_message_id, _ = await _create_message(db_manager, user_id=patient_id, wound_id=wound_a)
    user_turn_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_a, role="user", with_snapshot=False
    )
    other_wound_id, _ = await _create_message(db_manager, user_id=doctor_id, wound_id=wound_b)
    failed_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_a, status="failed"
    )
    legacy_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_a, with_snapshot=False
    )
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client)
        url = f"/api/v1/ai/reports/{wound_a}/archive"
        for foreign_id in (patient_message_id, user_turn_id, other_wound_id, 999999):
            denied = await client.post(url, headers=doctor, json={"message_id": foreign_id})
            assert denied.status_code == 404, denied.text
            assert denied.json()["detail"] == "Verified AI message not found"
        failed = await client.post(url, headers=doctor, json={"message_id": failed_id})
        assert failed.status_code == 409
        assert failed.json()["detail"] == "AI message is not eligible for archival"
        invalid = await client.post(url, headers=doctor, json={"message_id": 0})
        assert invalid.status_code == 422
        patient = await _login(client, "patient.li")
        forbidden = await client.post(url, headers=patient, json={"message_id": valid_id})
        assert forbidden.status_code == 403
        async with db_manager.sessionmaker() as session:
            assert (await session.scalar(select(func.count(AiReport.id)))) == 0
            for message_id in (
                valid_id,
                patient_message_id,
                user_turn_id,
                other_wound_id,
                failed_id,
                legacy_id,
            ):
                assert await session.get(AiMessage, message_id) is not None

        async def forbidden_online(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("legacy fast archive must not call online LLM routing or drafting")

        monkeypatch.setattr(orchestrator, "route_intent", forbidden_online)
        monkeypatch.setattr(orchestrator, "_synthesize_draft_via_llm", forbidden_online)
        started = time.perf_counter()
        legacy = await client.post(url, headers=doctor, json={"message_id": legacy_id})
        elapsed = time.perf_counter() - started
        assert legacy.status_code == 201, legacy.text
        assert elapsed < 2.0
        report = legacy.json()
        assert report["model_used"] == "local-deterministic-v1"
        assert report["verification"]["engine_used"] == "local-deterministic-v1"
        assert report["verification"]["verified_markdown"] == report["summary_md"]
        assert report["verification"]["source_ai_message_id"] == legacy_id
        assert report["verification_status"] in {"passed", "partial", "corrected"}
        assert "微环境与监测观测" in report["summary_md"]
        assert {check["task_key"] for check in report["verification"]["task_checks"]} == set(
            ALL_CLINICAL_TASKS
        )
        repeat = await client.post(url, headers=doctor, json={"message_id": legacy_id})
        assert repeat.status_code == 201, repeat.text
        assert repeat.json()["id"] == report["id"]
        async with db_manager.sessionmaker() as session:
            assert (await session.scalar(select(func.count(AiReport.id)))) == 1


@pytest.mark.parametrize(
    ("status", "markdown"),
    [
        (VerificationStatus.FAILED, "非空但不能归档的失败正文"),
        (VerificationStatus.PASSED, "   "),
    ],
)
async def test_fast_legacy_archive_rejects_failed_or_empty_verification(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    status: VerificationStatus,
    markdown: str,
) -> None:
    doctor_id, _, wound_id, _ = await _seed_context(db_manager, test_settings)
    legacy_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_id, with_snapshot=False
    )
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client)

        def failed_verifier(*args: Any, **kwargs: Any) -> VerificationResult:
            return VerificationResult(
                status=status,
                label="not archivable",
                layers=[],
                missing_data=[],
                verified_markdown=markdown,
            )

        monkeypatch.setattr(orchestrator, "verify_clinical_draft", failed_verifier)
        response = await client.post(
            f"/api/v1/ai/reports/{wound_id}/archive",
            headers=doctor,
            json={"message_id": legacy_id},
        )
        assert response.status_code == 409, response.text
        assert "snapshot is unavailable" in response.json()["detail"]
        async with db_manager.sessionmaker() as session:
            assert (await session.scalar(select(func.count(AiReport.id)))) == 0


async def test_concurrent_archives_of_same_legacy_message_create_one_report(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, _, wound_id, _ = await _seed_context(db_manager, test_settings)
    legacy_id, _ = await _create_message(
        db_manager, user_id=doctor_id, wound_id=wound_id, with_snapshot=False
    )
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client)
        url = f"/api/v1/ai/reports/{wound_id}/archive"
        responses = await asyncio.gather(
            *(client.post(url, headers=doctor, json={"message_id": legacy_id}) for _ in range(2))
        )
        assert [response.status_code for response in responses] == [201, 201], [
            response.text for response in responses
        ]
        ids = {response.json()["id"] for response in responses}
        assert len(ids) == 1
        async with db_manager.sessionmaker() as session:
            rows = list((await session.scalars(select(AiReport))).all())
            assert len(rows) == 1 and rows[0].id in ids
            assert rows[0].verification_json.count("source_ai_message_id") == 1


async def test_online_intent_keeps_every_task_for_explicit_complete_report(
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(
        update={"ai_api_key": "test-key", "ai_base_url": "https://example.com/v1"}
    )
    partial_plan = {
        "time_window_hours": 48,
        "run_trend": True,
        "run_healing": True,
        "run_rag": True,
        "rag_keywords": ["wound"],
        "recommended_charts": ["microenv_trend"],
        "question_focus": "general",
        "requires_forecast": False,
        "requested_tasks": ["microenv_interpretation"],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(partial_plan)}}]}
        )

    plan = await route_intent(
        question="生成完整结构化 AI 临床诊断报告",
        wound_type="DRUG_RESISTANT",
        role=UserRole.DOCTOR,
        settings=settings,
        transport=httpx.MockTransport(handler),
    )
    assert set(ALL_CLINICAL_TASKS).issubset(plan.requested_tasks)
