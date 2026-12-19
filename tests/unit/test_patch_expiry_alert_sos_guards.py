"""Unit tests for P1-09 (patch expiry), P1-10 (alert state machine), and P1-11 (SOS limits)."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import (
    Alert,
    Base,
    CareEvent,
    Device,
    MonitoringSession,
    Patch,
    Patient,
    User,
    Wound,
)
from app.models.base import now_mysql_naive
from app.schemas.telemetry import AlertUpdateRequest, SosCreateRequest
from app.services import clinical_service
from app.services.alert_service import trigger_sos, update_alert_status
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.consumers.broker import TelemetryBroker


class _RecordingBroker(TelemetryBroker):
    """In-memory broker subclass capturing emitted WebSocket payloads for assertions."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    async def broadcast_event(
        self,
        *,
        event_type: str,
        patient_id: int,
        wound_id: int,
        payload: dict[str, Any],
    ) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "patient_id": patient_id,
                "wound_id": wound_id,
                "payload": payload,
            }
        )


async def _doctor_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _patient_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "patient.li", "password": "WeimeiPatient#2026"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ---------------------------------------------------------------------------
# P1-09: Patch inventory expiry guards
# ---------------------------------------------------------------------------


async def test_p1_09_patch_expiry_and_status_guards_on_session_creation(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify UNUSED future/None succeed; expired/exact-boundary/non-UNUSED return 409 cleanly."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    fixed_now = datetime(2026, 12, 18, 12, 0, 0)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        active_sess = await session.scalar(
            select(MonitoringSession)
            .where(MonitoringSession.status == "ACTIVE")
            .order_by(MonitoringSession.id.asc())
            .limit(1)
        )
        assert active_sess is not None
        wound_id = active_sess.wound_id
        device_id = active_sess.device_id
        initial_sess_id = active_sess.id
        initial_patch_id = active_sess.patch_id

        patches = [
            Patch(
                patch_sn="PATCH-P109-EXPIRED",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="UNUSED",
                manufactured_at=fixed_now - timedelta(days=90),
                expires_at=fixed_now - timedelta(seconds=1),
            ),
            Patch(
                patch_sn="PATCH-P109-EXACT-NOW",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="UNUSED",
                manufactured_at=fixed_now - timedelta(days=90),
                expires_at=fixed_now,
            ),
            Patch(
                patch_sn="PATCH-P109-STATUS-EXPIRED",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="EXPIRED",
                manufactured_at=fixed_now - timedelta(days=90),
                expires_at=fixed_now + timedelta(days=30),
            ),
            Patch(
                patch_sn="PATCH-P109-STATUS-INUSE",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="IN_USE",
                manufactured_at=fixed_now - timedelta(days=5),
                expires_at=fixed_now + timedelta(days=30),
            ),
            Patch(
                patch_sn="PATCH-P109-STATUS-REPLACED",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="REPLACED",
                manufactured_at=fixed_now - timedelta(days=5),
                expires_at=fixed_now + timedelta(days=30),
            ),
            Patch(
                patch_sn="PATCH-P109-VALID-FUTURE",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="UNUSED",
                manufactured_at=fixed_now - timedelta(days=10),
                expires_at=fixed_now + timedelta(hours=1),
            ),
            Patch(
                patch_sn="PATCH-P109-VALID-NULL-EXP",
                batch_no="B2026-P109",
                patch_model="CHRONIC",
                shelf_life_hours=72,
                status="UNUSED",
                manufactured_at=fixed_now - timedelta(days=10),
                expires_at=None,
            ),
        ]
        session.add_all(patches)
        await session.commit()
        patch_ids = {p.patch_sn: p.id for p in patches}

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _doctor_headers(client)

        # 1. Past-expired UNUSED patch -> 409, active session & old patch unchanged
        r_exp = await client.post(
            "/api/v1/monitoring-sessions",
            headers=headers,
            json={
                "wound_id": wound_id,
                "device_id": device_id,
                "patch_id": patch_ids["PATCH-P109-EXPIRED"],
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert r_exp.status_code == 409
        assert "有效期" in r_exp.json()["detail"]

        # 2. Exact boundary expires_at == now -> 409, active session & old patch unchanged
        r_eq = await client.post(
            "/api/v1/monitoring-sessions",
            headers=headers,
            json={
                "wound_id": wound_id,
                "device_id": device_id,
                "patch_id": patch_ids["PATCH-P109-EXACT-NOW"],
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert r_eq.status_code == 409
        assert "有效期" in r_eq.json()["detail"]

        # 3. EXPIRED / IN_USE / REPLACED status patches -> 409
        for sn in (
            "PATCH-P109-STATUS-EXPIRED",
            "PATCH-P109-STATUS-INUSE",
            "PATCH-P109-STATUS-REPLACED",
        ):
            r_bad = await client.post(
                "/api/v1/monitoring-sessions",
                headers=headers,
                json={
                    "wound_id": wound_id,
                    "device_id": device_id,
                    "patch_id": patch_ids[sn],
                    "end_reason": "PATCH_CHANGE",
                },
            )
            assert r_bad.status_code == 409

        # Verify original ACTIVE session & patch were never modified by rejected swaps
        async with db_manager.sessionmaker() as verify_sess:
            orig_ms = await verify_sess.get(MonitoringSession, initial_sess_id)
            orig_patch = await verify_sess.get(Patch, initial_patch_id)
            exp_patch = await verify_sess.get(Patch, patch_ids["PATCH-P109-EXPIRED"])
            eq_patch = await verify_sess.get(Patch, patch_ids["PATCH-P109-EXACT-NOW"])
            assert orig_ms is not None and orig_ms.status == "ACTIVE"
            assert orig_patch is not None and orig_patch.status == "IN_USE"
            assert exp_patch is not None and exp_patch.status == "UNUSED"
            assert eq_patch is not None and eq_patch.status == "UNUSED"

        # 4. UNUSED with future expires_at -> 201
        r_future = await client.post(
            "/api/v1/monitoring-sessions",
            headers=headers,
            json={
                "wound_id": wound_id,
                "device_id": device_id,
                "patch_id": patch_ids["PATCH-P109-VALID-FUTURE"],
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert r_future.status_code == 201, r_future.text
        future_sid = r_future.json()["id"]
        assert initial_sess_id in r_future.json()["closed_session_ids"]

        # 5. UNUSED with expires_at=None -> 201
        r_null = await client.post(
            "/api/v1/monitoring-sessions",
            headers=headers,
            json={
                "wound_id": wound_id,
                "device_id": device_id,
                "patch_id": patch_ids["PATCH-P109-VALID-NULL-EXP"],
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert r_null.status_code == 201, r_null.text
        assert future_sid in r_null.json()["closed_session_ids"]


# ---------------------------------------------------------------------------
# P1-10: Monotonic alert state machine, idempotency, and concurrency safety
# ---------------------------------------------------------------------------


async def test_p1_10_alert_monotonic_transitions_idempotency_and_terminal_guard(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Verify OPEN->ACK->RESOLVED, idempotent repeats preserving first actor, and 409 on reverse."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    broker = _RecordingBroker()

    async with db_manager.sessionmaker() as session:
        active_sess = await session.scalar(
            select(MonitoringSession)
            .where(MonitoringSession.status == "ACTIVE")
            .order_by(MonitoringSession.id.asc())
            .limit(1)
        )
        assert active_sess is not None
        alert = Alert(
            session_id=active_sess.id,
            reading_id=None,
            alert_type="THRESHOLD",
            severity="WARNING",
            metric_name="ph",
            metric_value="7.95 pH",
            threshold_desc=">= 7.5 pH",
            title="创面 pH 偏高预警",
            recommendation="请复核渗出液与感染征象",
            status="OPEN",
            created_at=now_mysql_naive(),
        )
        direct_alert = Alert(
            session_id=active_sess.id,
            reading_id=None,
            alert_type="THRESHOLD",
            severity="CRITICAL",
            metric_name="ros",
            metric_value="380.0 μmol/L",
            threshold_desc=">= 350.0 μmol/L",
            title="创面 ROS 高危告警",
            recommendation="请立即处理",
            status="OPEN",
            created_at=now_mysql_naive(),
        )
        session.add_all([alert, direct_alert])
        await session.commit()
        alert_id = alert.id
        direct_alert_id = direct_alert.id

    doc1 = TokenPayload(
        user_id=101,
        username="dr.first",
        full_name="张首位 医师",
        role=UserRole.DOCTOR,
        linked_patient_id=None,
    )
    doc2 = TokenPayload(
        user_id=202,
        username="dr.second",
        full_name="李次位 医师",
        role=UserRole.DOCTOR,
        linked_patient_id=None,
    )

    async with db_manager.sessionmaker() as s:
        for doctor in (doc1, doc2):
            s.add(
                User(
                    id=doctor.user_id,
                    username=doctor.username,
                    full_name=doctor.full_name,
                    role=doctor.role.value,
                    password_hash="!",
                )
            )
        await s.commit()

    # 1. OPEN -> ACKNOWLEDGED by doc1 (writes ack metadata + broadcasts 1 event)
    async with db_manager.sessionmaker() as s:
        r_ack1 = await update_alert_status(
            s, alert_id, doc1, AlertUpdateRequest(status="ACKNOWLEDGED"), broker
        )
    assert r_ack1.status == "ACKNOWLEDGED"
    assert r_ack1.acknowledged_by_user_id == doc1.user_id
    assert r_ack1.acknowledged_by_name == doc1.full_name
    assert r_ack1.acknowledged_at is not None
    assert r_ack1.resolved_at is None
    assert len(broker.events) == 1
    assert broker.events[0]["payload"]["status"] == "ACKNOWLEDGED"

    # 2. ACKNOWLEDGED -> ACKNOWLEDGED by doc2 (idempotent 200, preserves doc1, NO broadcast)
    await asyncio.sleep(0.02)
    async with db_manager.sessionmaker() as s:
        r_ack2 = await update_alert_status(
            s, alert_id, doc2, AlertUpdateRequest(status="ACKNOWLEDGED"), broker
        )
    assert r_ack2.status == "ACKNOWLEDGED"
    assert r_ack2.acknowledged_by_user_id == doc1.user_id
    assert r_ack2.acknowledged_by_name == doc1.full_name
    assert r_ack2.acknowledged_at == r_ack1.acknowledged_at
    assert len(broker.events) == 1

    # 3. ACKNOWLEDGED -> RESOLVED by doc2 (preserves doc1 ack, sets resolved_at, broadcasts)
    async with db_manager.sessionmaker() as s:
        r_res1 = await update_alert_status(
            s, alert_id, doc2, AlertUpdateRequest(status="RESOLVED"), broker
        )
    assert r_res1.status == "RESOLVED"
    assert r_res1.acknowledged_by_user_id == doc1.user_id
    assert r_res1.acknowledged_by_name == doc1.full_name
    assert r_res1.acknowledged_at == r_ack1.acknowledged_at
    assert r_res1.resolved_at is not None
    assert len(broker.events) == 2
    assert broker.events[1]["payload"]["status"] == "RESOLVED"

    # 4. RESOLVED -> RESOLVED by doc1 (idempotent 200, preserves resolved_at & doc1, NO broadcast)
    await asyncio.sleep(0.02)
    async with db_manager.sessionmaker() as s:
        r_res2 = await update_alert_status(
            s, alert_id, doc1, AlertUpdateRequest(status="RESOLVED"), broker
        )
    assert r_res2.status == "RESOLVED"
    assert r_res2.resolved_at == r_res1.resolved_at
    assert r_res2.acknowledged_by_user_id == doc1.user_id
    assert len(broker.events) == 2

    # 5. RESOLVED -> ACKNOWLEDGED -> 409 Conflict, DB intact, NO broadcast
    async with db_manager.sessionmaker() as s:
        with pytest.raises(HTTPException) as exc_info:
            await update_alert_status(
                s, alert_id, doc2, AlertUpdateRequest(status="ACKNOWLEDGED"), broker
            )
    assert exc_info.value.status_code == 409
    assert len(broker.events) == 2

    async with db_manager.sessionmaker() as verify_s:
        persisted = await verify_s.get(Alert, alert_id)
        assert persisted is not None
        assert persisted.status == "RESOLVED"
        assert persisted.resolved_at == r_res1.resolved_at
        assert persisted.acknowledged_by_user_id == doc1.user_id
        assert persisted.acknowledged_at == r_ack1.acknowledged_at

    # 6. OPEN -> RESOLVED directly backfills missing ack fields and sets resolved_at
    async with db_manager.sessionmaker() as s:
        r_direct = await update_alert_status(
            s, direct_alert_id, doc2, AlertUpdateRequest(status="RESOLVED"), broker
        )
    assert r_direct.status == "RESOLVED"
    assert r_direct.acknowledged_by_user_id == doc2.user_id
    assert r_direct.acknowledged_by_name == doc2.full_name
    assert r_direct.acknowledged_at is not None
    assert r_direct.resolved_at is not None
    assert len(broker.events) == 3


async def test_p1_10_concurrent_alert_ack_and_resolve_never_reverses_state(
    tmp_path: Path,
) -> None:
    """Concurrent ACK & RESOLVED across independent AsyncSessions never regress RESOLVED."""
    db_file = tmp_path / "p1_10_concurrent_alerts.db"
    settings = Settings(
        app_env="test",
        db_backend="sqlite",
        sqlite_path=str(db_file),
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key=None,
        embedding_api_key=None,
    )
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 10},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db = DatabaseManager(settings=settings, engine=engine)
    try:
        now = now_mysql_naive().replace(microsecond=0)
        async with db.sessionmaker() as session:
            patient = Patient(
                patient_code="PAT-P110",
                name="并发测试患者",
                age=62,
                gender="男",
                ward="外科",
                baseline_glucose=6.5,
                attending_doctor="林医生",
            )
            session.add(patient)
            await session.flush()
            wound = Wound(
                patient_id=patient.id,
                wound_code="WD-P110",
                wound_type="POST_OP_SSI",
                wound_site="左前臂",
                initial_area_cm2=5.0,
                current_stage="INFLAMMATION",
                onset_date=now - timedelta(days=3),
            )
            device = Device(device_uid="ESP32-P110")
            patch = Patch(patch_sn="PATCH-P110", batch_no="B2026-P110", status="IN_USE")
            session.add_all([wound, device, patch])
            await session.flush()
            ms = MonitoringSession(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=patch.id,
                status="ACTIVE",
                started_at=now - timedelta(hours=1),
            )
            session.add(ms)
            await session.flush()

            alert_race = Alert(
                session_id=ms.id,
                alert_type="SOS",
                severity="CRITICAL",
                metric_name="sos",
                metric_value="剧烈疼痛",
                threshold_desc="患者端一键 SOS 触发",
                title="患者紧急 SOS 呼救",
                recommendation="请尽快响应",
                status="OPEN",
                created_at=now,
            )
            alert_ack_race = Alert(
                session_id=ms.id,
                alert_type="SOS",
                severity="CRITICAL",
                metric_name="sos",
                metric_value="渗液增多",
                threshold_desc="患者端一键 SOS 触发",
                title="患者紧急 SOS 呼救",
                recommendation="请尽快响应",
                status="OPEN",
                created_at=now,
            )
            session.add_all([alert_race, alert_ack_race])
            await session.commit()
            race_id = alert_race.id
            ack_race_id = alert_ack_race.id

        doc_a = TokenPayload(
            user_id=11,
            username="dr.a",
            full_name="医生甲",
            role=UserRole.DOCTOR,
            linked_patient_id=None,
        )
        doc_b = TokenPayload(
            user_id=22,
            username="dr.b",
            full_name="医生乙",
            role=UserRole.DOCTOR,
            linked_patient_id=None,
        )

        # Case A: Concurrent ACKNOWLEDGED vs RESOLVED on the same OPEN alert
        broker_a = _RecordingBroker()

        async def _do_update(
            aid: int,
            doc: TokenPayload,
            target_status: str,
            broker: _RecordingBroker,
        ) -> tuple[str, Any]:
            async with db.sessionmaker() as s:
                try:
                    res = await update_alert_status(
                        s,
                        aid,
                        doc,
                        AlertUpdateRequest(status=target_status),  # type: ignore[arg-type]
                        broker,
                    )
                    return ("ok", res)
                except HTTPException as exc:
                    return ("err", exc.status_code)

        res_ack, res_resolve = await asyncio.gather(
            _do_update(race_id, doc_a, "ACKNOWLEDGED", broker_a),
            _do_update(race_id, doc_b, "RESOLVED", broker_a),
        )

        assert res_resolve[0] == "ok"
        assert res_resolve[1].status == "RESOLVED"
        # ACK either ran before RESOLVED (ok) or lost to RESOLVED (409)
        assert res_ack[0] == "ok" or (res_ack[0] == "err" and res_ack[1] == 409)

        async with db.sessionmaker() as verify_s:
            final_alert = await verify_s.get(Alert, race_id)
            assert final_alert is not None
            assert final_alert.status == "RESOLVED"
            assert final_alert.resolved_at is not None
            assert final_alert.acknowledged_at is not None

        # WS broadcasts contain RESOLVED and never emit an ACK after RESOLVED lost with 409
        broadcast_statuses = [e["payload"]["status"] for e in broker_a.events]
        assert "RESOLVED" in broadcast_statuses
        if res_ack[0] == "err":
            assert broadcast_statuses == ["RESOLVED"]

        # Case B: Concurrent ACKNOWLEDGED by two doctors -> single transition broadcast, same actor
        broker_b = _RecordingBroker()
        r1, r2 = await asyncio.gather(
            _do_update(ack_race_id, doc_a, "ACKNOWLEDGED", broker_b),
            _do_update(ack_race_id, doc_b, "ACKNOWLEDGED", broker_b),
        )
        assert r1[0] == "ok" and r2[0] == "ok"
        assert r1[1].acknowledged_by_user_id == r2[1].acknowledged_by_user_id
        assert r1[1].acknowledged_at == r2[1].acknowledged_at
        assert len(broker_b.events) == 1
        assert broker_b.events[0]["payload"]["acknowledged_by_user_id"] == (
            r1[1].acknowledged_by_user_id
        )
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# P1-11: SOS symptom summary <= 64 chars & full preservation without truncation
# ---------------------------------------------------------------------------


async def test_p1_11_sos_short_empty_and_long_chinese_tags_preserve_full_info(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Verify empty, short, and 100+ char Chinese SOS tags succeed with len(metric_value)<=64."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        pat_headers = await _patient_headers(client)
        patients = (await client.get("/api/v1/patients", headers=pat_headers)).json()
        wound_id = patients[0]["wounds"][0]["id"]

        # 1. Empty symptom tags -> 201, metric_value == "紧急呼救"
        r_empty = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": [], "note": ""},
        )
        assert r_empty.status_code == 201, r_empty.text
        b_empty = r_empty.json()
        assert b_empty["metric_value"] == "紧急呼救"
        assert len(b_empty["metric_value"]) <= 64

        # 2. Multiple Chinese tags within 64 chars -> 201, preserved verbatim in metric_value
        short_tags = ["疼痛加剧", "红肿发热", "渗液明显增多"]
        r_short = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": short_tags, "note": "夜间痛醒，伴低热 37.9°C"},
        )
        assert r_short.status_code == 201, r_short.text
        b_short = r_short.json()
        assert b_short["metric_value"] == "疼痛加剧、红肿发热、渗液明显增多"
        assert len(b_short["metric_value"]) <= 64

        # 3. 100+ Chinese chars of symptom tags + long note -> 201, compact metric_value <= 64,
        #    full tags & note preserved verbatim in Alert.recommendation & CareEvent.detail
        long_tags = [
            "创面周围持续剧烈跳痛难以入睡",
            "红肿范围较昨日明显扩大且皮温升高",
            "黄绿色脓性渗液突然大量增多伴异味",
            "贴片边缘浸渍发白伴明显瘙痒刺痛感",
            "全身畏寒低热伴乏力头晕不适",
            "患肢远端麻木发凉感较前明显加重",
            "夜间换药后渗血浸透外层敷料",
            "创缘皮肤压痛明显影响正常活动",
            "   ",  # whitespace-only entry should be ignored
        ]
        clean_long_tags = [t.strip() for t in long_tags if t.strip()]
        full_tags_text = "、".join(clean_long_tags)
        assert len(full_tags_text) > 100
        long_note = (
            "患者主诉凌晨两点起疼痛加剧，测量体温 38.4°C，"
            "敷料外缘可见渗液透出，请求值班医生尽快评估。"
        )

        r_long = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": long_tags, "note": long_note},
        )
        assert r_long.status_code == 201, r_long.text
        b_long = r_long.json()
        assert len(b_long["metric_value"]) <= 64
        assert b_long["metric_value"].endswith(f"…(共{len(clean_long_tags)}项)")
        assert len(b_long["title"]) <= 160
        assert full_tags_text in b_long["recommendation"]
        assert long_note in b_long["recommendation"]

        # Verify DB Alert & CareEvent hold complete untruncated info
        async with db_manager.sessionmaker() as verify_s:
            db_alert = await verify_s.get(Alert, b_long["id"])
            assert db_alert is not None
            assert db_alert.metric_value == b_long["metric_value"]
            assert len(db_alert.metric_value) <= 64
            assert full_tags_text in db_alert.recommendation
            assert long_note in db_alert.recommendation

            latest_event = await verify_s.scalar(
                select(CareEvent)
                .where(CareEvent.wound_id == wound_id, CareEvent.event_type == "SOS_RESPONSE")
                .order_by(desc(CareEvent.id))
                .limit(1)
            )
            assert latest_event is not None
            assert full_tags_text in latest_event.detail
            assert long_note in latest_event.detail

        # 4. Direct service call verifying WS `sos` broadcast payload matches DB & API response
        broker = _RecordingBroker()
        async with db_manager.sessionmaker() as s:
            wound = await s.get(Wound, wound_id)
            assert wound is not None
            patient_user = TokenPayload(
                user_id=2,
                username="patient.li",
                full_name="李婉清",
                role=UserRole.PATIENT,
                linked_patient_id=wound.patient_id,
            )
            ws_resp = await trigger_sos(
                s,
                wound,
                patient_user,
                SosCreateRequest(symptom_tags=long_tags, note=long_note),
                broker,
            )
        assert len(broker.events) == 1
        ws_event = broker.events[0]
        assert ws_event["event_type"] == "sos"
        assert ws_event["wound_id"] == wound_id
        assert ws_event["payload"]["id"] == ws_resp.id
        assert ws_event["payload"]["metric_value"] == ws_resp.metric_value
        assert len(ws_event["payload"]["metric_value"]) <= 64
        assert full_tags_text in ws_event["payload"]["recommendation"]
        assert long_note in ws_event["payload"]["recommendation"]

        # 5. Schema anti-abuse limits (>30 tags or >2000 note chars -> 422)
        r_too_many = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": [f"症状{i}" for i in range(31)], "note": ""},
        )
        assert r_too_many.status_code == 422

        r_too_long_note = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": ["红肿"], "note": "痛" * 2001},
        )
        assert r_too_long_note.status_code == 422
