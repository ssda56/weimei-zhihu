"""SQLite lifecycle tests. InnoDB multi-connection lock scheduling needs MySQL validation."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import event, func, select

from app.api.deps import get_current_user
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import (
    AiReport,
    Alert,
    CareEvent,
    Device,
    KineticsAssessment,
    KnowledgeDoc,
    Patch,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models import DemoPatchPolicy as Policy
from app.models import MonitoringSession as MS
from app.models.base import now_mysql_naive
from app.services import demo_lifecycle_service as demo
from app.services.clinical_service import compute_patch_lifecycle
from app.services.seed_service import seed_demo_data_if_empty

ROOT = "/api/v1/demo/patch-lifecycle"


@pytest.fixture
async def setup(db_manager, test_settings):
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(test_settings, db_manager)
    async with db_manager.sessionmaker() as session:
        user = await session.scalar(select(User).where(User.role == "DOCTOR"))
        doctor = TokenPayload(user.id, user.username, user.full_name, UserRole.DOCTOR, None)
    app.dependency_overrides[get_current_user] = lambda: doctor
    app.state.telemetry_pipeline.broker.broadcast_event = AsyncMock(return_value=1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield app, c, doctor
    await app.state.simulator_adapter.shutdown_all()


@pytest.mark.parametrize(
    ("seconds", "state"),
    [
        (86401, "NORMAL"),
        (86400, "EXPIRING_SOON"),
        (21600, "EXPIRING_SOON"),
        (21540, "CRITICAL"),
        (60, "CRITICAL"),
        (0, "EXPIRED"),
    ],
)
def test_boundaries(seconds, state):
    now = now_mysql_naive()
    x = compute_patch_lifecycle(
        now - timedelta(seconds=259200 - seconds),
        72,
        now,
        is_simulated=False,
        demo_time_offset_seconds=999999,
    )
    assert x.remaining_seconds == seconds and x.patch_lifecycle_status == state


async def history(db):
    async with db.sessionmaker() as s:
        return {
            t.__name__: await s.scalar(select(func.count()).select_from(t))
            for t in (
                SensorReading,
                Alert,
                AiReport,
                WoundMeasurement,
                KineticsAssessment,
                KnowledgeDoc,
                CareEvent,
                Patch,
                MS,
            )
        }


async def test_progress_and_restart(setup, db_manager):
    app, c, _ = setup
    items = (await c.get(ROOT)).json()["items"]
    assert [i["patient_name"] for i in items] == ["陈建国", "张明远", "周秀兰", "李婉清"]
    for i, h in zip(items, (48, 66, 14, 32), strict=True):
        assert abs(i["remaining_seconds"] - (72 - h) * 3600) < 10
        assert i["is_simulated"]
    first = items[0]
    wid = first["wound_id"]
    url = f"{ROOT}/patients/{wid}"

    async def times():
        async with db_manager.sessionmaker() as s:
            return list(
                await s.scalars(select(SensorReading.recorded_at).order_by(SensorReading.id))
            )

    before = await times()
    for h in [0, 12, 36, 60, 71, 72]:
        r = await c.post(url + "/progress", json={"used_hours": h})
        assert r.status_code == 200, r.text
        item = r.json()["items"][0]
        assert item["started_at"] == first["started_at"]
        assert abs(item["effective_used_seconds"] - 3600 * h) <= 1
        assert item["hold_expired"] == (h == 72)
    assert before == await times()
    assert item["lifecycle_status"] == "EXPIRED"
    assert (await c.post(url + "/progress", json={"used_hours": 73})).status_code == 422
    await c.patch(url, json={"auto_rotate_enabled": False})
    async with db_manager.sessionmaker() as s:
        await demo.ensure_demo_policies_initialized(s)
        await s.commit()
    result = (await c.get(ROOT)).json()["items"][0]
    assert result["hold_expired"] and not result["auto_rotate_enabled"]
    await c.patch(url, json={"auto_rotate_enabled": True})
    assert (await demo.overview(db_manager)).items[0].session_id == first["session_id"]
    after = (await c.post(url + "/rotate")).json()["items"][0]
    assert after["session_id"] != first["session_id"] and after["remaining_seconds"] >= 259199
    notification = app.state.telemetry_pipeline.broker.broadcast_event.await_args.kwargs
    assert (
        notification["event_type"] == "session_updated"
        and notification["patient_id"] == first["patient_id"]
    )
    assert "手动模拟换片" in notification["payload"]["care_event"]["title"]


async def test_rotation_and_stream(setup, db_manager, monkeypatch):
    app, c, _ = setup
    pipe = app.state.telemetry_pipeline
    sim = app.state.simulator_adapter
    old = (await demo.overview(db_manager)).items[1]
    # Pause between real ticks, after the loop has released its DB connection.
    tick = asyncio.Event()
    resume = asyncio.Event()

    async def pause(interval):
        tick.set()
        await resume.wait()
        resume.clear()

    monkeypatch.setattr(
        "app.services.telemetry.adapters.sim_adapter.asyncio",
        SimpleNamespace(
            create_task=asyncio.create_task, CancelledError=asyncio.CancelledError, sleep=pause
        ),
    )
    async with db_manager.sessionmaker() as s:
        await sim.start_stream(
            db_manager, s, wound_id=old.wound_id, device_uid=None, scenario="NORMAL_HEALING"
        )
    await asyncio.wait_for(tick.wait(), 5)
    tick.clear()
    bank = pipe.normalizer.kalman_bank
    assert any(k[0] == old.session_id for k in bank._states)
    before = await history(db_manager)
    await demo.set_demo_patch_progress(db_manager, pipe, old.wound_id, 72, hold_expired=False)
    await asyncio.gather(
        *(demo.check_and_rotate_expired_demo_sessions(db_manager, pipe) for _ in range(2))
    )
    new = (await demo.overview(db_manager)).items[1]
    assert new.rotation_count == 1 and new.session_id != old.session_id
    assert not any(k[0] == old.session_id for k in bank._states)
    for name in ["Patch", "MonitoringSession", "CareEvent"]:
        before[name] += 1
    assert before == await history(db_manager)
    async with db_manager.sessionmaker() as s:
        assert (await s.get(MS, old.session_id)).status == "CLOSED"
        assert (await s.get(Patch, old.patch_id)).status == "REPLACED"
        rotated = await s.get(MS, new.session_id)
        assert rotated is not None
        assert rotated.cumulative_lacs_release_pct == 0
        assert rotated.lacs_integral_source_mode == ""
        assert rotated.lacs_last_assessed_at is None
        assert rotated.lacs_last_assessment_id is None
        assert rotated.lacs_last_release_rate_pct is None
        assert (await s.get(Patch, new.patch_id)).status == "IN_USE"
        assert new.patch_sn.startswith("PATCH-SIM-")
        assert "模拟自动换片" in await s.scalar(
            select(CareEvent.title).where(CareEvent.session_id == new.session_id)
        )
    resume.set()
    await asyncio.wait_for(tick.wait(), 5)
    assert any(k[0] == new.session_id for k in bank._states)
    await sim.shutdown_all()
    async with db_manager.sessionmaker() as s:
        assert (
            await s.scalar(
                select(SensorReading.seq_no).where(SensorReading.session_id == new.session_id)
            )
            == 1
        )


async def test_long_stop_and_retry(setup, db_manager, sqlite_engine):
    app, c, _ = setup
    pipeline = app.state.telemetry_pipeline
    items = (await demo.overview(db_manager)).items
    for i in items[1:]:
        await demo.set_rotation(db_manager, pipeline, False, i.wound_id)
    future = now_mysql_naive() + timedelta(days=15)
    before = await history(db_manager)

    def fail(conn, cursor, statement, params, ctx, many):
        if statement.startswith("INSERT INTO t_care_event"):
            raise RuntimeError("rollback")

    event.listen(sqlite_engine.sync_engine, "before_cursor_execute", fail)
    try:
        await demo.check_and_rotate_expired_demo_sessions(db_manager, pipeline, now=future)
    finally:
        event.remove(sqlite_engine.sync_engine, "before_cursor_execute", fail)
    assert await history(db_manager) == before
    for _ in range(2):
        await demo.check_and_rotate_expired_demo_sessions(db_manager, pipeline, now=future)
    for name in ["Patch", "MonitoringSession", "CareEvent"]:
        before[name] += 1
    assert await history(db_manager) == before
    new = (await demo.overview(db_manager, future)).items[0]
    assert new.rotation_count == 1 and new.started_at == future and new.remaining_seconds == 259200


async def test_real_isolation_reset_and_roles(setup, db_manager):
    app, c, _ = setup
    async with db_manager.sessionmaker() as s:
        p = Patient(
            patient_code="REAL", name="真实", age=40, gender="男", ward="A", attending_doctor="医生"
        )
        d = Device(device_uid="real")
        h = Patch(patch_sn="real", batch_no="real", status="IN_USE")
        s.add_all([p, d, h])
        await s.flush()
        w = Wound(patient_id=p.id, wound_code="real", wound_site="foot", wound_type="DIABETIC_FOOT")
        s.add(w)
        await s.flush()
        m = MS(
            wound_id=w.id,
            device_id=d.id,
            patch_id=h.id,
            started_at=now_mysql_naive() - timedelta(days=5),
        )
        s.add_all(
            [
                m,
                Policy(
                    patient_id=p.id,
                    wound_id=w.id,
                    preset_key="bad",
                    default_used_hours=24,
                    default_scenario="NORMAL_HEALING",
                ),
                AiReport(
                    wound_id=w.id,
                    wound_stage="A",
                    lacs_release_advice="",
                    summary_md="keep",
                    model_used="offline",
                ),
            ]
        )
        await s.commit()
    before = await history(db_manager)
    url = f"{ROOT}/patients/{w.id}"
    for path, data in [
        (url + "/progress", {"used_hours": 1}),
        (url + "/rotate", {}),
        (ROOT + "/reset", {"wound_id": w.id}),
    ]:
        assert (await c.post(path, json=data)).status_code == 404
    await demo.check_and_rotate_expired_demo_sessions(db_manager, app.state.telemetry_pipeline)
    r = await c.post(ROOT + "/reset", json={})
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 4
    after = await history(db_manager)
    assert after["SensorReading"] == before["SensorReading"] + 4
    for table in ("AiReport", "KnowledgeDoc", "WoundMeasurement"):
        assert before[table] == after[table]
    async with db_manager.sessionmaker() as s:
        assert (await s.get(MS, m.id)).status == "ACTIVE"
        assert (await s.get(Patch, h.id)).status == "IN_USE"
        for i in r.json()["items"]:
            assert abs(i["effective_used_seconds"] - i["default_used_hours"] * 3600) < 5
            assert (
                await s.scalar(
                    select(SensorReading.data_source).where(
                        SensorReading.session_id == i["session_id"]
                    )
                )
                == "SIMULATOR"
            )
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        2, "pt", "病人", UserRole.PATIENT, 1
    )
    for method, path, data in [
        ("GET", "", None),
        ("PATCH", "/settings", {"global_auto_rotate_enabled": True}),
        ("PATCH", "/patients/1", {"auto_rotate_enabled": True}),
        ("POST", "/patients/1/progress", {"used_hours": 1}),
        ("POST", "/patients/1/rotate", {}),
        ("POST", "/reset", {}),
    ]:
        assert (await c.request(method, ROOT + path, json=data)).status_code == 403


async def test_global_and_manual_inventory(setup, db_manager):
    app, c, _ = setup
    item = (await demo.overview(db_manager)).items[0]
    url = f"{ROOT}/patients/{item.wound_id}"
    await c.patch(ROOT + "/settings", json={"global_auto_rotate_enabled": False})
    await c.post(url + "/progress", json={"used_hours": 72, "hold_expired": False})
    await demo.check_and_rotate_expired_demo_sessions(db_manager, app.state.telemetry_pipeline)
    assert (await demo.overview(db_manager)).items[0].session_id == item.session_id
    r = await c.patch(ROOT + "/settings", json={"global_auto_rotate_enabled": True})
    assert r.json()["items"][0]["rotation_count"] == 1
    await c.post(url + "/progress", json={"used_hours": 72})
    async with db_manager.sessionmaker() as s:
        spare = await s.scalar(select(Patch).where(Patch.patch_sn == "PATCH-WM-201"))
        assert not spare.is_simulated
    r = await c.post(
        "/api/v1/monitoring-sessions",
        json=dict(wound_id=item.wound_id, device_id=item.device_id, patch_id=spare.id),
    )
    assert r.status_code == 201 and not r.json()["is_simulated"]
    assert (await c.post(url + "/rotate")).status_code == 404
    async with db_manager.sessionmaker() as s:
        policy = await s.scalar(select(Policy).where(Policy.wound_id == item.wound_id))
        assert not policy.hold_expired and policy.demo_time_offset_seconds == 0
        assert (await s.get(Patch, spare.id)).status == "IN_USE"


async def test_startup_recovery_and_stop(setup, db_manager, test_settings):
    app, _, _ = setup
    item = (await demo.overview(db_manager)).items[0]
    await demo.set_demo_patch_progress(
        db_manager, app.state.telemetry_pipeline, item.wound_id, 72, hold_expired=False
    )
    settings = test_settings.model_copy(
        update={
            "app_env": "development",
            "mqtt_broker_host": None,
            "demo_lifecycle_check_interval_seconds": 0.05,
        }
    )
    restarted = create_app(settings, db_manager)
    async with restarted.router.lifespan_context(restarted):
        monitor = restarted.state.demo_lifecycle_monitor
        assert not monitor.task.done()
        current = (await demo.overview(db_manager)).items[0]
        assert current.session_id != item.session_id and current.rotation_count == 1
    assert monitor.task.done()


async def test_each_simulation_flag_required(setup, db_manager):
    app, c, _ = setup
    item = (await demo.overview(db_manager)).items[0]
    url = f"{ROOT}/patients/{item.wound_id}"
    await demo.set_demo_patch_progress(
        db_manager, app.state.telemetry_pipeline, item.wound_id, 72, hold_expired=False
    )
    async with db_manager.sessionmaker() as s:
        for model, key in [
            (Patient, item.patient_id),
            (Device, item.device_id),
            (Patch, item.patch_id),
            (MS, item.session_id),
        ]:
            record = await s.get(model, key)
            record.is_simulated = False
            await s.commit()
            await demo.check_and_rotate_expired_demo_sessions(
                db_manager, app.state.telemetry_pipeline
            )
            assert (await c.post(url + "/rotate")).status_code == 404
            assert (await c.post(url + "/progress", json={"used_hours": 24})).status_code == 404
            assert (
                await c.post(ROOT + "/reset", json={"wound_id": item.wound_id})
            ).status_code == 404
            record.is_simulated = True
            await s.commit()
    current = (await demo.overview(db_manager)).items[0]
    assert current.session_id == item.session_id and current.remaining_seconds == 0


async def test_concurrent_manual_requests(setup, db_manager):
    app, _, doctor = setup
    first = (await demo.overview(db_manager)).items[0]
    await asyncio.gather(
        *(
            demo.rotate_demo_patch_now(
                db_manager, app.state.telemetry_pipeline, first.wound_id, doctor
            )
            for _ in range(2)
        )
    )
    after = (await demo.overview(db_manager)).items[0]
    assert after.rotation_count == 1 and after.session_id != first.session_id
