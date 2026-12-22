"""Doctor-scoped deletion of archived AI reports without touching source chats."""

import json

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import AiMessage, AiReport, AiSession, User, Wound
from app.services.seed_service import seed_demo_data_if_empty


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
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


def _report(wound_id: int, title: str, *, source_message_id: int | None = None) -> AiReport:
    verification = {"status": "passed", "label": "ok", "layers": [], "missing_data": []}
    if source_message_id is not None:
        verification["source_ai_message_id"] = source_message_id
    return AiReport(
        wound_id=wound_id,
        wound_stage="INFLAMMATION",
        infection_risk_score=0,
        predicted_healing_days=9.4,
        lacs_release_advice="继续规范换药并动态监测",
        verification_status="passed",
        summary_md=f"### {title}\n\n已校验的归档报告正文。",
        charts_json="[]",
        verification_json=json.dumps(verification, ensure_ascii=False),
        citations_json="[]",
        model_used="test-model",
    )


async def test_doctor_deletes_only_target_report_and_preserves_source_chat(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    doctor_id, _, wound_a, wound_b = await _seed_context(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        ai_session = AiSession(user_id=doctor_id, wound_id=wound_a, title="报告来源会话")
        session.add(ai_session)
        await session.flush()
        source_message = AiMessage(
            ai_session_id=ai_session.id,
            role="assistant",
            content="已校验的会话回答，不应随报告删除。",
            verification_status="passed",
            model_used="test-model",
        )
        session.add(source_message)
        await session.flush()
        target = _report(wound_a, "待删除报告", source_message_id=source_message.id)
        sibling = _report(wound_a, "同创面保留报告")
        other_wound = _report(wound_b, "其他创面报告")
        session.add_all([target, sibling, other_wound])
        await session.flush()
        target_id, sibling_id, other_id = target.id, sibling.id, other_wound.id
        source_session_id, source_message_id = ai_session.id, source_message.id
        await session.commit()

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        response = await client.delete(f"/api/v1/ai/reports/{wound_a}/{target_id}", headers=doctor)
        assert response.status_code == 200, response.text
        assert response.json() == {"id": target_id, "deleted": True}

        listed = await client.get(f"/api/v1/ai/reports/{wound_a}", headers=doctor)
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [sibling_id]
        async with db_manager.sessionmaker() as session:
            assert await session.get(AiReport, target_id) is None
            assert await session.get(AiReport, sibling_id) is not None
            assert await session.get(AiReport, other_id) is not None
            assert await session.get(AiSession, source_session_id) is not None
            assert await session.get(AiMessage, source_message_id) is not None
            assert (await session.scalar(select(func.count(AiReport.id)))) == 2

        repeat = await client.delete(f"/api/v1/ai/reports/{wound_a}/{target_id}", headers=doctor)
        assert repeat.status_code == 404
        assert repeat.json()["detail"] == "AI report not found"


async def test_report_delete_enforces_wound_ownership_role_and_valid_ids(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    _, _, wound_a, wound_b = await _seed_context(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        report_a = _report(wound_a, "创面 A 报告")
        report_b = _report(wound_b, "创面 B 报告")
        session.add_all([report_a, report_b])
        await session.flush()
        report_a_id, report_b_id = report_a.id, report_b.id
        await session.commit()

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        patient = await _login(client, "patient.li", "WeimeiPatient#2026")

        unauthenticated = await client.delete(f"/api/v1/ai/reports/{wound_a}/{report_a_id}")
        assert unauthenticated.status_code == 401
        forbidden = await client.delete(
            f"/api/v1/ai/reports/{wound_a}/{report_a_id}", headers=patient
        )
        assert forbidden.status_code == 403
        cross_wound = await client.delete(
            f"/api/v1/ai/reports/{wound_a}/{report_b_id}", headers=doctor
        )
        assert cross_wound.status_code == 404
        assert cross_wound.json()["detail"] == "AI report not found"
        missing = await client.delete(f"/api/v1/ai/reports/{wound_a}/999999", headers=doctor)
        assert missing.status_code == 404
        for invalid_id in ("0", "-1", "not-a-number"):
            invalid = await client.delete(
                f"/api/v1/ai/reports/{wound_a}/{invalid_id}", headers=doctor
            )
            assert invalid.status_code == 422, invalid.text

        async with db_manager.sessionmaker() as session:
            assert await session.get(AiReport, report_a_id) is not None
            assert await session.get(AiReport, report_b_id) is not None
            assert (await session.scalar(select(func.count(AiReport.id)))) == 2

        # The same doctor may delete the report once when using its owning wound path.
        owned = await client.delete(f"/api/v1/ai/reports/{wound_a}/{report_a_id}", headers=doctor)
        assert owned.status_code == 200, owned.text
        async with db_manager.sessionmaker() as session:
            assert await session.get(AiReport, report_a_id) is None
            assert await session.get(AiReport, report_b_id) is not None
