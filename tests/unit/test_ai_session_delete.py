"""AI conversation deletion: ownership, cascade, failure rollback and non-resurrection."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import AiMessage, AiReport, AiSession, User, Wound
from app.schemas.common import VerificationStatus
from app.services.ai import orchestrator
from app.services.ai.schemas import VerificationResult
from app.services.seed_service import seed_demo_data_if_empty


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _seed_context(
    db_manager: DatabaseManager, test_settings: Settings
) -> tuple[int, int, int, int, TokenPayload]:
    """Return `(doctor_id, patient_id, wound_a_id, wound_b_id, doctor_payload)`."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        doctor = await session.scalar(select(User).where(User.username == "dr.lin"))
        patient = await session.scalar(select(User).where(User.username == "patient.li"))
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        assert doctor is not None and patient is not None and len(wounds) >= 2
        payload = TokenPayload(
            user_id=doctor.id,
            username=doctor.username,
            full_name=doctor.full_name,
            role=UserRole.DOCTOR,
            linked_patient_id=None,
        )
        return doctor.id, patient.id, wounds[0].id, wounds[1].id, payload


async def _create_session(
    db_manager: DatabaseManager,
    *,
    user_id: int,
    wound_id: int | None,
    title: str,
    turns: list[tuple[str, str]],
) -> tuple[int, list[int]]:
    async with db_manager.sessionmaker() as session:
        row = AiSession(user_id=user_id, wound_id=wound_id, title=title)
        session.add(row)
        await session.flush()
        messages = [
            AiMessage(
                ai_session_id=row.id,
                role=role,
                content=content,
                verification_status="passed",
                model_used="user" if role == "user" else "test-model",
            )
            for role, content in turns
        ]
        session.add_all(messages)
        await session.flush()
        ids = (row.id, [message.id for message in messages])
        await session.commit()
        return ids


async def _message_ids(db_manager: DatabaseManager, session_id: int) -> list[int]:
    async with db_manager.sessionmaker() as session:
        rows = await session.scalars(
            select(AiMessage.id)
            .where(AiMessage.ai_session_id == session_id)
            .order_by(AiMessage.id.asc())
        )
        return list(rows.all())


async def test_delete_own_session_cascades_messages_and_preserves_everything_else(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, patient_id, wound_a, _, _ = await _seed_context(db_manager, test_settings)
    target_id, target_messages = await _create_session(
        db_manager,
        user_id=doctor_id,
        wound_id=wound_a,
        title="待删除会话",
        turns=[("user", "第一问"), ("assistant", "第一答")],
    )
    sibling_id, sibling_messages = await _create_session(
        db_manager,
        user_id=doctor_id,
        wound_id=wound_a,
        title="保留会话",
        turns=[("user", "保留问题"), ("assistant", "保留回答")],
    )
    foreign_id, foreign_messages = await _create_session(
        db_manager,
        user_id=patient_id,
        wound_id=wound_a,
        title="他人会话",
        turns=[("user", "他人的问题")],
    )
    async with db_manager.sessionmaker() as session:
        report = AiReport(
            wound_id=wound_a,
            wound_stage="INFLAMMATION",
            lacs_release_advice="保持创面清洁",
            summary_md="已归档报告",
            model_used="test-model",
        )
        session.add(report)
        await session.flush()
        report_id = report.id
        await session.commit()

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unauthenticated = await client.delete(f"/api/v1/ai/sessions/{target_id}")
        assert unauthenticated.status_code == 401
        assert await _message_ids(db_manager, target_id) == target_messages

        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        deleted = await client.delete(f"/api/v1/ai/sessions/{target_id}", headers=doctor)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"id": target_id, "deleted": True}

        async with db_manager.sessionmaker() as session:
            assert await session.get(AiSession, target_id) is None
            assert await session.get(AiSession, sibling_id) is not None
            assert await session.get(AiSession, foreign_id) is not None
            stored_report = await session.get(AiReport, report_id)
            assert stored_report is not None
            assert stored_report.summary_md == "已归档报告"
        assert await _message_ids(db_manager, target_id) == []
        assert await _message_ids(db_manager, sibling_id) == sibling_messages
        assert await _message_ids(db_manager, foreign_id) == foreign_messages

        repeat = await client.delete(f"/api/v1/ai/sessions/{target_id}", headers=doctor)
        assert repeat.status_code == 404
        assert repeat.json()["detail"] == "AI conversation session not found"

        reuse = await client.post(
            "/api/v1/ai/chat/stream",
            headers=doctor,
            json={
                "wound_id": wound_a,
                "question": "尝试复用已删除会话",
                "ai_session_id": target_id,
            },
        )
        assert reuse.status_code == 404, reuse.text
        assert reuse.json()["detail"] == "AI conversation session not found"
        assert "text/event-stream" not in reuse.headers.get("content-type", "")

        listed = await client.get(f"/api/v1/ai/sessions?wound_id={wound_a}", headers=doctor)
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [sibling_id]
        async with db_manager.sessionmaker() as session:
            assert (
                await session.scalar(
                    select(func.count(AiMessage.id)).where(AiMessage.ai_session_id == target_id)
                )
                == 0
            )
            assert (
                await session.scalar(
                    select(func.count(AiSession.id)).where(AiSession.user_id == doctor_id)
                )
                == 1
            )


async def test_delete_rejects_foreign_missing_and_invalid_sessions_and_allows_owner_patient(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    _, patient_id, _, _, _ = await _seed_context(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        patient = await session.get(User, patient_id)
        assert patient is not None and patient.linked_patient_id is not None
        own_wound_id = await session.scalar(
            select(Wound.id)
            .where(Wound.patient_id == patient.linked_patient_id)
            .order_by(Wound.id.asc())
        )
        assert own_wound_id is not None
    patient_session_id, patient_messages = await _create_session(
        db_manager,
        user_id=patient_id,
        wound_id=own_wound_id,
        title="患者自己的会话",
        turns=[("user", "我的护理问题"), ("assistant", "居家护理回答")],
    )

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        foreign = await client.delete(f"/api/v1/ai/sessions/{patient_session_id}", headers=doctor)
        assert foreign.status_code == 404, foreign.text
        assert foreign.json()["detail"] == "AI conversation session not found"
        assert await _message_ids(db_manager, patient_session_id) == patient_messages
        missing = await client.delete("/api/v1/ai/sessions/999999", headers=doctor)
        assert missing.status_code == 404
        assert missing.json()["detail"] == "AI conversation session not found"
        for invalid_id in ("0", "-1", "not-a-number"):
            invalid = await client.delete(f"/api/v1/ai/sessions/{invalid_id}", headers=doctor)
            assert invalid.status_code == 422, invalid.text
        assert await _message_ids(db_manager, patient_session_id) == patient_messages

        # A patient may permanently delete a conversation they own, independent of doctor RBAC.
        patient_headers = await _login(client, "patient.li", "WeimeiPatient#2026")
        own_delete = await client.delete(
            f"/api/v1/ai/sessions/{patient_session_id}", headers=patient_headers
        )
        assert own_delete.status_code == 200, own_delete.text
        assert own_delete.json() == {"id": patient_session_id, "deleted": True}
        assert await _message_ids(db_manager, patient_session_id) == []
        async with db_manager.sessionmaker() as session:
            assert await session.get(AiSession, patient_session_id) is None


async def test_delete_rolls_back_child_messages_when_parent_delete_fails(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, _, wound_a, _, _ = await _seed_context(db_manager, test_settings)
    session_id, message_ids = await _create_session(
        db_manager,
        user_id=doctor_id,
        wound_id=wound_a,
        title="事务回滚会话",
        turns=[("user", "问题"), ("assistant", "回答")],
    )
    async with db_manager.sessionmaker() as session:
        await session.execute(
            text(
                "CREATE TRIGGER fail_ai_session_delete BEFORE DELETE ON t_ai_session "
                "BEGIN SELECT RAISE(ABORT, 'forced delete failure'); END"
            )
        )
        await session.commit()
    async with db_manager.sessionmaker() as session:
        with pytest.raises(SQLAlchemyError):
            await orchestrator.delete_user_ai_session(
                session, ai_session_id=session_id, user_id=doctor_id
            )
    async with db_manager.sessionmaker() as session:
        assert await session.get(AiSession, session_id) is not None
    assert await _message_ids(db_manager, session_id) == message_ids
    async with db_manager.sessionmaker() as session:
        await session.execute(text("DROP TRIGGER fail_ai_session_delete"))
        await session.commit()


async def test_persist_after_delete_refuses_explicit_session_and_never_creates_replacement(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, _, wound_a, _, doctor_payload = await _seed_context(db_manager, test_settings)
    session_id, _ = await _create_session(
        db_manager,
        user_id=doctor_id,
        wound_id=wound_a,
        title="已校验后待持久化",
        turns=[("user", "旧问题")],
    )
    async with db_manager.sessionmaker() as validated:
        await orchestrator.validate_ai_session_binding(
            validated,
            ai_session_id=session_id,
            user_id=doctor_payload.user_id,
            wound_id=wound_a,
        )
        await validated.commit()
    async with db_manager.sessionmaker() as deleting:
        await orchestrator.delete_user_ai_session(
            deleting, ai_session_id=session_id, user_id=doctor_id
        )

    verification = VerificationResult(
        status=VerificationStatus.PASSED,
        label="ok",
        layers=[],
        missing_data=[],
        verified_markdown="- 测试回答",
    )
    with pytest.raises(orchestrator.AiSessionNotFoundError):
        await orchestrator._persist_chat_turn(
            db_manager,
            user_id=doctor_id,
            wound_id=wound_a,
            ai_session_id=session_id,
            question="删除后的迟到回答",
            verification=verification,
            pipeline_trace=[],
            charts=[],
            citations=[],
            model_used="test-model",
        )
    async with db_manager.sessionmaker() as session:
        assert await session.get(AiSession, session_id) is None
        assert (await session.scalar(select(func.count(AiSession.id)))) == 0
        assert (await session.scalar(select(func.count(AiMessage.id)))) == 0
