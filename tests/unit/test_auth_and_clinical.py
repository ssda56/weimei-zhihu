"""Unit tests for Auth (Argon2id + JWT), RBAC isolation, clinical CRUD & atomic patch swap."""

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import Base, CareEvent, MonitoringSession, Patch
from app.services.seed_service import seed_demo_data_if_empty


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, object]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_seed_idempotency_and_auth_rbac_isolation(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    first_seed = await seed_demo_data_if_empty(db_manager, test_settings)
    second_seed = await seed_demo_data_if_empty(db_manager, test_settings)
    assert first_seed is True
    assert second_seed is False

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Demo accounts login & /auth/me
        doc_auth = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        pat_auth = await _login(client, "patient.li", "WeimeiPatient#2026")
        doc_headers = {"Authorization": f"Bearer {doc_auth['access_token']}"}
        pat_headers = {"Authorization": f"Bearer {pat_auth['access_token']}"}

        me_resp = await client.get("/api/v1/auth/me", headers=doc_headers)
        assert me_resp.status_code == 200
        assert me_resp.json()["role"] == "DOCTOR"

        # 2. Invalid credentials rejected with 401
        bad_login = await client.post(
            "/api/v1/auth/login",
            json={"username": "dr.lin", "password": "wrong-password"},
        )
        assert bad_login.status_code == 401

        # 3. Registration round-trip
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": "nurse.wang",
                "password": "NursePassword#2026",
                "full_name": "王护师",
                "role": "DOCTOR",
            },
        )
        assert reg_resp.status_code == 201
        assert reg_resp.json()["user"]["username"] == "nurse.wang"

        # 4. DOCTOR sees all 4 patients; PATIENT only sees self (李婉清)
        doc_patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        pat_patients = (await client.get("/api/v1/patients", headers=pat_headers)).json()
        assert len(doc_patients) == 4
        assert len(pat_patients) == 1
        assert pat_patients[0]["name"] == "李婉清"

        other_wound_id = doc_patients[0]["wounds"][0]["id"]
        own_wound_id = pat_patients[0]["wounds"][0]["id"]

        # 5. PATIENT blocked (403) from other patient's wound & clinician-only endpoints
        assert (
            await client.get(f"/api/v1/wounds/{other_wound_id}/readings", headers=pat_headers)
        ).status_code == 403
        assert (
            await client.get(f"/api/v1/wounds/{other_wound_id}/measurements", headers=pat_headers)
        ).status_code == 403
        assert (await client.get("/api/v1/devices", headers=pat_headers)).status_code == 403
        assert (await client.get("/api/v1/patches", headers=pat_headers)).status_code == 403
        assert (
            await client.post(
                "/api/v1/simulator/inject",
                headers=pat_headers,
                json={"scenario": "NORMAL_HEALING"},
            )
        ).status_code == 403

        # 6. PATIENT may record ONLY PATIENT_SYMPTOM on own wound (403 for DEBRIDEMENT)
        bad_ev = await client.post(
            f"/api/v1/wounds/{own_wound_id}/care-events",
            headers=pat_headers,
            json={"event_type": "DEBRIDEMENT", "title": "非法操作"},
        )
        assert bad_ev.status_code == 403

        ok_ev = await client.post(
            f"/api/v1/wounds/{own_wound_id}/care-events",
            headers=pat_headers,
            json={
                "event_type": "PATIENT_SYMPTOM",
                "title": "创面轻微发痒",
                "detail": "无红肿热痛",
            },
        )
        assert ok_ev.status_code == 201
        assert ok_ev.json()["event_type"] == "PATIENT_SYMPTOM"


async def test_atomic_patch_replacement_single_active_session(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_auth = await _login(client, "dr.lin", "WeimeiDoctor#2026")
        doc_headers = {"Authorization": f"Bearer {doc_auth['access_token']}"}

        patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        wound = patients[0]["wounds"][0]
        old_session = wound["active_session"]
        assert old_session is not None

        unused_patches = (
            await client.get("/api/v1/patches?status=UNUSED", headers=doc_headers)
        ).json()
        assert len(unused_patches) >= 1
        new_patch_id = unused_patches[0]["id"]

        # Replace patch atomically
        resp = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound["id"],
                "device_id": old_session["device_id"],
                "patch_id": new_patch_id,
                "end_reason": "PATCH_CHANGE",
                "detail": "常规 72h 更换新贴片",
            },
        )
        assert resp.status_code == 201, resp.text
        created = resp.json()
        assert old_session["id"] in created["closed_session_ids"]
        assert created["patch_change_event_id"] is not None

    # Verify DB invariants directly via real SQL queries
    async with db_manager.sessionmaker() as session:
        active_for_wound = list(
            (
                await session.scalars(
                    select(MonitoringSession).where(
                        MonitoringSession.wound_id == wound["id"],
                        MonitoringSession.status == "ACTIVE",
                    )
                )
            ).all()
        )
        assert len(active_for_wound) == 1
        assert active_for_wound[0].id == created["id"]

        active_for_device = list(
            (
                await session.scalars(
                    select(MonitoringSession).where(
                        MonitoringSession.device_id == old_session["device_id"],
                        MonitoringSession.status == "ACTIVE",
                    )
                )
            ).all()
        )
        assert len(active_for_device) == 1

        old_patch = await session.scalar(select(Patch).where(Patch.id == old_session["patch_id"]))
        new_patch = await session.scalar(select(Patch).where(Patch.id == new_patch_id))
        assert old_patch is not None and old_patch.status == "REPLACED"
        assert new_patch is not None and new_patch.status == "IN_USE"

        patch_event = await session.scalar(
            select(CareEvent).where(CareEvent.id == created["patch_change_event_id"])
        )
        assert patch_event is not None
        assert patch_event.event_type == "PATCH_CHANGE"
        assert patch_event.session_id == created["id"]


async def test_db_partial_unique_index_enforces_single_active_session(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """SQLite partial unique indexes reject duplicate ACTIVE sessions per wound or per device."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        active_sessions = list(
            (
                await session.scalars(
                    select(MonitoringSession)
                    .where(MonitoringSession.status == "ACTIVE")
                    .order_by(MonitoringSession.id.asc())
                )
            ).all()
        )
        assert len(active_sessions) >= 2
        s1_wound_id, s1_device_id = active_sessions[0].wound_id, active_sessions[0].device_id
        s2_wound_id, s2_device_id = active_sessions[1].wound_id, active_sessions[1].device_id
        unused = await session.scalar(select(Patch).where(Patch.status == "UNUSED").limit(1))
        assert unused is not None
        unused_id = unused.id

        # Duplicate ACTIVE on same wound_id (different device_id) -> IntegrityError
        session.add(
            MonitoringSession(
                wound_id=s1_wound_id,
                device_id=s2_device_id,
                patch_id=unused_id,
                status="ACTIVE",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        # Duplicate ACTIVE on same device_id (different wound_id) -> IntegrityError
        session.add(
            MonitoringSession(
                wound_id=s2_wound_id,
                device_id=s1_device_id,
                patch_id=unused_id,
                status="ACTIVE",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        # Multiple CLOSED sessions on the same wound/device are allowed
        closed_a = MonitoringSession(
            wound_id=s1_wound_id,
            device_id=s1_device_id,
            patch_id=unused_id,
            status="CLOSED",
            end_reason="PATCH_CHANGE",
        )
        closed_b = MonitoringSession(
            wound_id=s1_wound_id,
            device_id=s1_device_id,
            patch_id=unused_id,
            status="CLOSED",
            end_reason="PATCH_CHANGE",
        )
        session.add_all([closed_a, closed_b])
        await session.commit()


async def test_concurrent_patch_replacement_and_disposable_patch_claim(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """Verify real multi-connection concurrency for same-wound swap and cross-wound patch race."""
    db_file = tmp_path / "concurrency_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 10},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    file_db = DatabaseManager(settings=test_settings, engine=engine)
    try:
        await seed_demo_data_if_empty(file_db, test_settings)
        # Ensure we have at least 3 UNUSED patches for both concurrency scenarios
        async with file_db.sessionmaker() as session:
            extra_patches = [
                Patch(
                    patch_sn=f"WM-CONC-2026-{idx:03d}",
                    batch_no="B2026-CONC",
                    patch_model="CHRONIC",
                    status="UNUSED",
                )
                for idx in range(1, 4)
            ]
            session.add_all(extra_patches)
            await session.commit()

        app = create_app(settings=test_settings, db=file_db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            doc_auth = await _login(client, "dr.lin", "WeimeiDoctor#2026")
            doc_headers = {"Authorization": f"Bearer {doc_auth['access_token']}"}

            patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
            wound1 = patients[0]["wounds"][0]
            wound2 = patients[1]["wounds"][0]
            w1_sess = wound1["active_session"]
            w2_sess = wound2["active_session"]
            assert w1_sess is not None and w2_sess is not None

            unused_patches = (
                await client.get("/api/v1/patches?status=UNUSED", headers=doc_headers)
            ).json()
            assert len(unused_patches) >= 3
            patch_a = unused_patches[0]["id"]
            patch_b = unused_patches[1]["id"]
            contested_patch = unused_patches[2]["id"]

            # Scenario 1: Same wound concurrently replaces with two different UNUSED patches
            resp_1a, resp_1b = await asyncio.gather(
                client.post(
                    "/api/v1/monitoring-sessions",
                    headers=doc_headers,
                    json={
                        "wound_id": wound1["id"],
                        "device_id": w1_sess["device_id"],
                        "patch_id": patch_a,
                        "end_reason": "PATCH_CHANGE",
                        "detail": "并发换片 A",
                    },
                ),
                client.post(
                    "/api/v1/monitoring-sessions",
                    headers=doc_headers,
                    json={
                        "wound_id": wound1["id"],
                        "device_id": w1_sess["device_id"],
                        "patch_id": patch_b,
                        "end_reason": "PATCH_CHANGE",
                        "detail": "并发换片 B",
                    },
                ),
            )
            statuses_s1 = sorted([resp_1a.status_code, resp_1b.status_code])
            assert statuses_s1 in ([201, 201], [201, 409]), (resp_1a.text, resp_1b.text)

            async with file_db.sessionmaker() as session:
                active_w1 = list(
                    (
                        await session.scalars(
                            select(MonitoringSession).where(
                                MonitoringSession.wound_id == wound1["id"],
                                MonitoringSession.status == "ACTIVE",
                            )
                        )
                    ).all()
                )
                active_d1 = list(
                    (
                        await session.scalars(
                            select(MonitoringSession).where(
                                MonitoringSession.device_id == w1_sess["device_id"],
                                MonitoringSession.status == "ACTIVE",
                            )
                        )
                    ).all()
                )
                assert len(active_w1) == 1
                assert len(active_d1) == 1
                assert active_w1[0].id == active_d1[0].id

            # Scenario 2: Two different wounds concurrently compete for the SAME UNUSED patch
            resp_2a, resp_2b = await asyncio.gather(
                client.post(
                    "/api/v1/monitoring-sessions",
                    headers=doc_headers,
                    json={
                        "wound_id": wound1["id"],
                        "device_id": w1_sess["device_id"],
                        "patch_id": contested_patch,
                        "end_reason": "PATCH_CHANGE",
                        "detail": "创面 1 争抢贴片",
                    },
                ),
                client.post(
                    "/api/v1/monitoring-sessions",
                    headers=doc_headers,
                    json={
                        "wound_id": wound2["id"],
                        "device_id": w2_sess["device_id"],
                        "patch_id": contested_patch,
                        "end_reason": "PATCH_CHANGE",
                        "detail": "创面 2 争抢贴片",
                    },
                ),
            )
            statuses_s2 = sorted([resp_2a.status_code, resp_2b.status_code])
            assert statuses_s2 == [201, 409], (resp_2a.text, resp_2b.text)

            async with file_db.sessionmaker() as session:
                bound_count = int(
                    (
                        await session.scalar(
                            select(func.count(MonitoringSession.id)).where(
                                MonitoringSession.patch_id == contested_patch
                            )
                        )
                    )
                    or 0
                )
                assert bound_count == 1
                patch_row = await session.scalar(select(Patch).where(Patch.id == contested_patch))
                assert patch_row is not None and patch_row.status == "IN_USE"
                # Both wounds still have exactly 1 ACTIVE session each
                for wid in (wound1["id"], wound2["id"]):
                    cnt = int(
                        (
                            await session.scalar(
                                select(func.count(MonitoringSession.id)).where(
                                    MonitoringSession.wound_id == wid,
                                    MonitoringSession.status == "ACTIVE",
                                )
                            )
                        )
                        or 0
                    )
                    assert cnt == 1
    finally:
        await file_db.close()
