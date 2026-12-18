"""Evidence windows, precise healing eligibility and terminal SSE behavior."""

import asyncio
import json
from datetime import timedelta
from itertools import groupby
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.models import (
    AiMessage,
    AiSession,
    Device,
    MonitoringSession,
    Patch,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.services.ai import orchestrator as ai
from app.services.ai.healing_service import analyze_wound_healing
from app.services.ai.trend_service import analyze_wound_trends
from app.services.rag.ingestion import DocumentMetadata, ingest_document

DOCTOR = TokenPayload(
    user_id=1, username="doctor", full_name="医师", role=UserRole.DOCTOR, linked_patient_id=None
)


@pytest.fixture
async def wound(db_manager: DatabaseManager) -> Wound:
    async with db_manager.sessionmaker() as db:
        db.add_all(
            [
                User(
                    id=1, username="doctor", full_name="医师", role="DOCTOR", password_hash="unused"
                ),
                Patient(
                    id=1,
                    patient_code="P1",
                    name="张女士",
                    age=50,
                    gender="女",
                    ward="A",
                    attending_doctor="医师",
                ),
                Device(id=1, device_uid="D1"),
                Patch(id=1, patch_sn="P1", batch_no="B1"),
            ]
        )
        await db.flush()
        record = Wound(
            patient_id=1,
            wound_code="W1",
            wound_site="左足",
            wound_type="DIABETIC_FOOT",
            initial_area_cm2=6,
        )
        db.add(record)
        await db.flush()
        db.add(
            MonitoringSession(
                id=1,
                wound_id=record.id,
                device_id=1,
                patch_id=1,
                started_at=now_mysql_naive() - timedelta(days=4),
            )
        )
        await db.commit()
        return record


def reading(
    seq: int, hours: float, source: str = "HARDWARE_WIFI", quality: str = "VALID"
) -> SensorReading:
    return SensorReading(
        session_id=1,
        seq_no=seq,
        recorded_at=now_mysql_naive() - timedelta(hours=hours),
        ph_value=6.8,
        ros_umol=30,
        glucose_mmol=5,
        temp_c=36,
        humidity_pct=60,
        conductivity_ms=6,
        data_source=source,
        quality_status=quality,
    )


async def test_fixed_window(db_manager: DatabaseManager, wound: Wound) -> None:
    async with db_manager.sessionmaker() as db:
        db.add_all([reading(i, h) for i, h in enumerate([0.5, 2, 4, 8, 14, 23, 30])])
        db.add_all(
            [
                reading(10, 0.2, "SIMULATOR"),
                reading(11, 7, quality="INVALID"),
                reading(12, 3, quality="SUSPECT"),
                reading(13, -1),
            ]
        )
        await db.commit()
        for hours, valid, suspect, invalid in [
            (1, 1, 0, 0),
            (6, 3, 1, 0),
            (24, 6, 1, 1),
            (48, 7, 1, 1),
        ]:
            result = await analyze_wound_trends(db, wound_id=wound.id, time_window_hours=hours)
            assert result.recent_24h_valid_count == 6
            assert result.context_mode == "CLINICAL"
            assert (result.valid_count, result.suspect_count, result.invalid_excluded_count) == (
                valid,
                suspect,
                invalid,
            )
            assert result.span_hours < hours
            assert result.latest_data_source == "HARDWARE_WIFI"
            assert len(result.series_points) == valid + suspect + invalid
            assert all(p["data_source"] == "HARDWARE_WIFI" for p in result.series_points)


async def test_old_clinical_history_isolates_demo(
    db_manager: DatabaseManager, wound: Wound
) -> None:
    async with db_manager.sessionmaker() as db:
        db.add_all([reading(1, 30), reading(2, 0.5, "SIMULATOR")])
        await db.commit()
        for hours in [1, 48]:
            result = await analyze_wound_trends(db, wound_id=wound.id, time_window_hours=hours)
            assert result.recent_24h_valid_count == 0
            demo = await analyze_wound_trends(
                db, wound_id=wound.id, time_window_hours=hours, source_policy="demo_sim_only"
            )
            assert demo.recent_24h_valid_count == 1


def measurements(wound: Wound, minutes: int, start: float, end: float) -> list[WoundMeasurement]:
    now = now_mysql_naive()
    return [
        WoundMeasurement(
            wound_id=wound.id, measured_at=now - timedelta(minutes=minutes), area_cm2=start
        ),
        WoundMeasurement(wound_id=wound.id, measured_at=now, area_cm2=end),
    ]


@pytest.mark.parametrize(
    ("minutes", "start", "end", "status"),
    [
        (1439, 6, 4, "INSUFFICIENT_DATA"),
        (1440, 6, 4, "ELIGIBLE"),
        (2880, 4, 0, "ZERO_AREA_PENDING_CONFIRMATION"),
        (1440, 4, 4, "NON_DECREASING_AREA"),
        (1440, 4, 4.5, "NON_DECREASING_AREA"),
    ],
)
async def test_forecast_boundary(
    db_manager: DatabaseManager, wound: Wound, minutes: int, start: float, end: float, status: str
) -> None:
    async with db_manager.sessionmaker() as db:
        db.add_all(measurements(wound, minutes, start, end))
        await db.commit()
        result = await analyze_wound_healing(db, wound_id=wound.id, recent_24h_valid_readings=3)
        assert result.forecast_status == status
        assert result.forecast_eligible == (minutes >= 1440)
        if minutes < 1440:
            assert result.measurement_span_hours == 23.9
            assert result.area_slope_cm2_per_day is None
        if status == "ELIGIBLE":
            assert result.measurement_span_hours == 24
            assert result.predicted_healing_days == 2
            assert result.predicted_healing_range_days == (1.6, 2.5)
        else:
            assert result.predicted_healing_days is None
            assert result.predicted_healing_range_days is None


@pytest.fixture
async def chat(
    db_manager: DatabaseManager, wound: Wound, test_settings: Settings
) -> dict[str, Any]:
    async with db_manager.sessionmaker() as db:
        db.add_all(measurements(wound, 2880, 4, 0))
        db.add_all([reading(1, 0.5), reading(2, 8), reading(3, 18)])
        await db.commit()
    return dict(
        db=db_manager,
        wound=wound,
        current_user=DOCTOR,
        settings=test_settings,
        question="请评估创面愈合周期",
    )


async def collect(chat: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    events = []
    async for block in ai.stream_verified_chat_sse(**chat):
        if block.startswith(":"):
            continue
        name, data = block.strip().splitlines()
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


async def test_sse_success_and_unrelated_rag(
    chat: dict[str, Any], db_manager: DatabaseManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with db_manager.sessionmaker() as db:
        await ingest_document(
            db,
            filename="guide.md",
            content_bytes="糖尿病足护理需关注局部感染及渗出液变化，建议定期复诊。".encode(),
            metadata=DocumentMetadata(title="糖尿病足护理指南"),
            settings=chat["settings"],
        )
    monkeypatch.setattr(
        ai,
        "route_intent",
        AsyncMock(
            return_value=ai.IntentPlan(
                time_window_hours=1, requires_forecast=True, rag_keywords=["量子卫星火星轨道计算"]
            )
        ),
    )
    events = await collect(chat)
    assert [name for name, _ in groupby(k for k, _ in events)] == [
        "stage",
        "verification",
        "verified_chunk",
        "charts",
        "citations",
        "done",
    ]
    payloads = dict(events)
    assert payloads["verification"]["status"] == "partial"
    assert payloads["citations"]["citations"] == []
    body = "".join(data["delta"] for k, data in events if k == "verified_chunk")
    assert "0.00 cm²" in body and "上皮化" in body and "确认临床愈合状态" in body
    assert "未检索到直接相关文献依据" in body and "[1]" not in body
    assert "2.0 天" not in body
    async with db_manager.sessionmaker() as db:
        saved = list(await db.scalars(select(AiMessage).order_by(AiMessage.id)))
        assert [m.role for m in saved] == ["user", "assistant"]
        assert saved[-1].id == payloads["done"]["message_id"]
        assert saved[-1].content == body
        assert saved[-1].ai_session_id == payloads["done"]["ai_session_id"]


async def test_reconciliation_resets_prediction(
    db_manager: DatabaseManager, wound: Wound, test_settings: Settings
) -> None:
    async with db_manager.sessionmaker() as db:
        db.add_all(measurements(wound, 1440, 6, 4))
        db.add(reading(1, 0.5))
        await db.commit()
    _, result, _ = await ai._gather_three_way_evidence(
        db_manager, wound=wound, intent=ai.IntentPlan(), settings=test_settings
    )
    assert not result.forecast_eligible and result.forecast_status == "INSUFFICIENT_DATA"
    assert result.predicted_healing_days is None and result.predicted_healing_range_days is None


@pytest.mark.parametrize(
    ("target", "code", "stage"),
    [
        ("route_intent", "pipeline_error", "intent"),
        ("analyze_wound_trends", "evidence_error", "parallel_evidence"),
        ("_synthesize_draft_via_llm", "verification_error", "draft"),
        ("verify_clinical_draft", "verification_error", "verify"),
        ("build_whitelisted_charts", "chart_error", "emit"),
        ("commit", "persistence_error", "emit"),
    ],
)
async def test_terminal_failure(
    chat: dict[str, Any],
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    code: str,
    stage: str,
) -> None:
    failure = RuntimeError("private-diagnostic")
    if target == "commit":
        monkeypatch.setattr(AsyncSession, "commit", AsyncMock(side_effect=failure))
    else:
        mock = AsyncMock if asyncio.iscoroutinefunction(getattr(ai, target)) else Mock
        monkeypatch.setattr(ai, target, mock(side_effect=failure))
    events = await collect(chat)
    names = [k for k, _ in events]
    assert names[-2:] == ["stage", "error"] and "done" not in names and names.count("error") == 1
    data = events[-1][1]
    assert data["code"] == code and data["stage"] == stage and data["message"]
    assert data["terminal"] is True and data["persisted"] is False
    assert "private-diagnostic" not in str(events)
    assert any(s["key"] == stage and s["status"] == "error" for s in events[-2][1]["steps"])
    if target == "commit":
        assert (
            names.index("verification") < names.index("verified_chunk") < names.index("citations")
        )
    else:
        assert set(names) == {"stage", "error"}
    async with db_manager.sessionmaker() as db:
        assert await db.scalar(select(AiMessage.id)) is None
        assert await db.scalar(select(AiSession.id)) is None


async def test_aclose_cancels_evidence_children(
    chat: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = set()
    cleaned = set()

    async def blocked(*args: Any, **kwargs: Any) -> None:
        task = asyncio.current_task()
        tasks.add(task)
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.add(task)

    for name in ("retrieve_evidence", "analyze_wound_trends", "analyze_wound_healing"):
        monkeypatch.setattr(ai, name, blocked)
    stream = ai.stream_verified_chat_sse(**chat)
    async with asyncio.timeout(6):
        async for block in stream:
            if block.startswith(":") and tasks:
                break
        assert len(tasks) == 3
        await asyncio.wait_for(stream.aclose(), timeout=1)
    assert cleaned == tasks and all(task.cancelled() for task in tasks)


@pytest.mark.parametrize("target", ["route_intent", "_synthesize_draft_via_llm"])
async def test_cancelled_consumer_drains_current_task(
    chat: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def blocked(*args: Any, **kwargs: Any) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(ai, target, blocked)
    consumer = asyncio.create_task(collect(chat))
    await asyncio.wait_for(started.wait(), timeout=3)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(consumer, timeout=1)
    assert stopped.is_set()
