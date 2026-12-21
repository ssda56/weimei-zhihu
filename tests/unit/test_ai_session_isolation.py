"""Phase 17 P1-01: AI conversation `(user_id, wound_id, ai_session_id)` ownership isolation."""

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import AiMessage, AiSession, User, Wound
from app.schemas.common import VerificationStatus
from app.services.ai import orchestrator
from app.services.ai.schemas import VerificationResult
from app.services.seed_service import seed_demo_data_if_empty


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ").strip()
        elif line.startswith("data: "):
            events.append((name, json.loads(line.removeprefix("data: "))))
    return events


def _parse_blocks(blocks: list[str]) -> list[tuple[str, dict[str, Any]]]:
    texts = [block for block in blocks if not block.startswith(":")]
    return _parse_sse("\n".join(texts))


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _seed_context(
    db_manager: DatabaseManager, test_settings: Settings
) -> tuple[int, int, int, TokenPayload]:
    """Return `(doctor_id, wound_a_id, wound_b_id, doctor_payload)`."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        doctor = await session.scalar(select(User).where(User.username == "dr.lin"))
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        assert doctor is not None and len(wounds) >= 2
        payload = TokenPayload(
            user_id=doctor.id,
            username=doctor.username,
            full_name=doctor.full_name,
            role=UserRole.DOCTOR,
            linked_patient_id=None,
        )
        return doctor.id, wounds[0].id, wounds[1].id, payload


async def _chat(
    client: AsyncClient, headers: dict[str, str], wound_id: int, question: str
) -> tuple[int, list[tuple[str, dict[str, Any]]]]:
    response = await client.post(
        "/api/v1/ai/chat/stream",
        headers=headers,
        json={"wound_id": wound_id, "question": question},
    )
    return response.status_code, _parse_sse(response.text) if response.status_code == 200 else []


async def test_p1_01_cross_wound_session_returns_409_before_sse_and_never_archives(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    _, wound_a, wound_b, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        status, events = await _chat(client, doctor, wound_a, "请评估当前创面微环境趋势")
        assert status == 200
        done = next(data for name, data in events if name == "done")
        ai_session_id = int(done["ai_session_id"])

        async with db_manager.sessionmaker() as session:
            created = await session.get(AiSession, ai_session_id)
            assert created is not None and created.wound_id == wound_a
            assert created.user_id is not None
            message_count_before = int(
                (
                    await session.scalar(
                        select(func.count(AiMessage.id)).where(
                            AiMessage.ai_session_id == ai_session_id
                        )
                    )
                )
                or 0
            )
            total_messages_before = int(
                (await session.scalar(select(func.count(AiMessage.id)))) or 0
            )
            wound_b_sessions_before = int(
                (
                    await session.scalar(
                        select(func.count(AiSession.id)).where(AiSession.wound_id == wound_b)
                    )
                )
                or 0
            )
        assert message_count_before == 2

        conflict = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doctor,
            json={
                "wound_id": wound_b,
                "question": "试图把创面 A 的会话写入创面 B",
                "ai_session_id": ai_session_id,
            },
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["detail"] == "AI session does not belong to the specified wound"
        assert "text/event-stream" not in conflict.headers.get("content-type", "")

        async with db_manager.sessionmaker() as session:
            assert (
                await session.scalar(
                    select(func.count(AiMessage.id)).where(AiMessage.ai_session_id == ai_session_id)
                )
                == message_count_before
            )
            assert (await session.scalar(select(func.count(AiMessage.id)))) == total_messages_before
            assert (
                await session.scalar(
                    select(func.count(AiSession.id)).where(AiSession.wound_id == wound_b)
                )
                == wound_b_sessions_before
            )


async def test_p1_01_other_user_or_missing_session_returns_404_and_invalid_id_is_422(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    _, wound_a, _, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        async with db_manager.sessionmaker() as session:
            patient_user = await session.scalar(select(User).where(User.username == "patient.li"))
            assert patient_user is not None
            other = AiSession(user_id=patient_user.id, wound_id=wound_a, title="other user session")
            session.add(other)
            await session.commit()
            other_id = other.id
            next_id = int((await session.scalar(select(func.max(AiSession.id)))) or 0) + 1000
            messages_before = int((await session.scalar(select(func.count(AiMessage.id)))) or 0)

        for session_id in (other_id, next_id):
            response = await client.post(
                "/api/v1/ai/chat/stream",
                headers=doctor,
                json={
                    "wound_id": wound_a,
                    "question": "请分析趋势",
                    "ai_session_id": session_id,
                },
            )
            assert response.status_code == 404, response.text
            assert response.json()["detail"] == "AI conversation session not found"
            assert "text/event-stream" not in response.headers.get("content-type", "")

        invalid_id = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doctor,
            json={"wound_id": wound_a, "question": "q", "ai_session_id": 0},
        )
        assert invalid_id.status_code == 422

        async with db_manager.sessionmaker() as session:
            assert (await session.scalar(select(func.count(AiMessage.id)))) == messages_before


async def test_p1_01_same_wound_reuses_session_and_wound_scoped_list_is_rbac_guarded(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, wound_a, wound_b, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        patient = await _login(client, "patient.li", "WeimeiPatient#2026")
        status, events = await _chat(client, doctor, wound_a, "第一轮：分析微环境")
        assert status == 200
        first_done = next(data for name, data in events if name == "done")
        ai_session_id = int(first_done["ai_session_id"])

        second = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doctor,
            json={
                "wound_id": wound_a,
                "question": "第二轮：继续同一创面会话",
                "ai_session_id": ai_session_id,
            },
        )
        assert second.status_code == 200, second.text
        second_done = next(data for name, data in _parse_sse(second.text) if name == "done")
        assert second_done["ai_session_id"] == ai_session_id
        async with db_manager.sessionmaker() as session:
            assert (
                await session.scalar(
                    select(func.count(AiMessage.id)).where(AiMessage.ai_session_id == ai_session_id)
                )
                == 4
            )
            assert (
                await session.scalar(
                    select(func.count(AiSession.id)).where(AiSession.user_id == doctor_id)
                )
                == 1
            )

        filtered_a = await client.get(f"/api/v1/ai/sessions?wound_id={wound_a}", headers=doctor)
        assert filtered_a.status_code == 200
        rows_a = filtered_a.json()
        assert [row["id"] for row in rows_a] == [ai_session_id]
        assert rows_a[0]["wound_id"] == wound_a and len(rows_a[0]["messages"]) == 4

        filtered_b = await client.get(f"/api/v1/ai/sessions?wound_id={wound_b}", headers=doctor)
        assert filtered_b.status_code == 200
        assert filtered_b.json() == []
        all_rows = await client.get("/api/v1/ai/sessions", headers=doctor)
        assert all_rows.status_code == 200
        assert [row["id"] for row in all_rows.json()] == [ai_session_id]

        denied = await client.get(f"/api/v1/ai/sessions?wound_id={wound_a}", headers=patient)
        assert denied.status_code == 403
        async with db_manager.sessionmaker() as session:
            patient_user = await session.scalar(select(User).where(User.username == "patient.li"))
            assert patient_user is not None and patient_user.linked_patient_id is not None
            own_wound_id = await session.scalar(
                select(Wound.id)
                .where(Wound.patient_id == patient_user.linked_patient_id)
                .order_by(Wound.id.asc())
            )
            assert own_wound_id is not None
        own_wound = await client.get(
            f"/api/v1/ai/sessions?wound_id={own_wound_id}", headers=patient
        )
        # The patient is linked to this seeded wound; authorization must succeed there.
        assert own_wound.status_code == 200
        assert own_wound.json() == []
        zero = await client.get("/api/v1/ai/sessions?wound_id=0", headers=doctor)
        assert zero.status_code == 422


async def test_p1_01_direct_stream_entry_and_persist_reject_cross_wound_without_writes(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, wound_a, wound_b, doctor_payload = await _seed_context(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        owned = AiSession(user_id=doctor_id, wound_id=wound_a, title="owned")
        session.add(owned)
        await session.commit()
        ai_session_id = owned.id
        wound_b_obj = await session.get(Wound, wound_b)
        assert wound_b_obj is not None
        session_count_before = int((await session.scalar(select(func.count(AiSession.id)))) or 0)
        message_count_before = int((await session.scalar(select(func.count(AiMessage.id)))) or 0)

    blocks = [
        block
        async for block in orchestrator.stream_verified_chat_sse(
            db_manager,
            wound=wound_b_obj,
            question="跨创面直接调用不得归档",
            current_user=doctor_payload,
            settings=test_settings,
            ai_session_id=ai_session_id,
        )
    ]
    events = _parse_blocks(blocks)
    assert events and events[-1][0] == "error"
    payload = events[-1][1]
    assert payload["code"] == "session_mismatch"
    assert payload["persisted"] is False and payload["terminal"] is True
    assert "done" not in [name for name, _ in events]

    verification = VerificationResult(
        status=VerificationStatus.PASSED,
        label="ok",
        layers=[],
        missing_data=[],
        verified_markdown="- 测试",
    )
    with pytest.raises(orchestrator.AiSessionWoundMismatchError):
        await orchestrator._persist_chat_turn(
            db_manager,
            user_id=doctor_id,
            wound_id=wound_b,
            ai_session_id=ai_session_id,
            question="跨创面持久化不得写入",
            verification=verification,
            pipeline_trace=[],
            charts=[],
            citations=[],
            model_used="local",
        )
    with pytest.raises(orchestrator.AiSessionNotFoundError):
        await orchestrator._persist_chat_turn(
            db_manager,
            user_id=doctor_id,
            wound_id=wound_a,
            ai_session_id=999999,
            question="不存在的会话",
            verification=verification,
            pipeline_trace=[],
            charts=[],
            citations=[],
            model_used="local",
        )
    async with db_manager.sessionmaker() as session:
        assert (await session.scalar(select(func.count(AiSession.id)))) == session_count_before
        assert (await session.scalar(select(func.count(AiMessage.id)))) == message_count_before
        still = await session.get(AiSession, ai_session_id)
        assert still is not None and still.wound_id == wound_a


async def test_p1_01_legacy_null_wound_session_is_kept_but_not_reusable(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, wound_a, _, _ = await _seed_context(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with db_manager.sessionmaker() as session:
        legacy = AiSession(user_id=doctor_id, wound_id=None, title="legacy null wound")
        session.add(legacy)
        await session.commit()
        legacy_id = legacy.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        all_rows = await client.get("/api/v1/ai/sessions", headers=doctor)
        assert all_rows.status_code == 200
        assert legacy_id in [row["id"] for row in all_rows.json()]
        filtered = await client.get(f"/api/v1/ai/sessions?wound_id={wound_a}", headers=doctor)
        assert filtered.status_code == 200
        assert legacy_id not in [row["id"] for row in filtered.json()]
        conflict = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doctor,
            json={
                "wound_id": wound_a,
                "question": "历史空创面会话不可被新创面复用",
                "ai_session_id": legacy_id,
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "AI session does not belong to the specified wound"

    async with db_manager.sessionmaker() as session:
        still = await session.get(AiSession, legacy_id)
        assert still is not None and still.wound_id is None
        assert (
            await session.scalar(
                select(func.count(AiMessage.id)).where(AiMessage.ai_session_id == legacy_id)
            )
            == 0
        )
