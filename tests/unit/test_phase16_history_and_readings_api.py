"""Phase 16 P1-07: wound session history and per-session reading provenance isolation API."""

from datetime import timedelta

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import MonitoringSession, Patch
from app.models.base import now_mysql_naive
from app.schemas.common import DataSource
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.pipeline import TelemetryPipeline
from tests.unit.phase16_helpers import ingest_once, login_headers, make_envelope

DOCTOR_USERNAME = "dr.lin"
DOCTOR_PASSWORD = "WeimeiDoctor#2026"
PATIENT_USERNAME = "patient.li"
PATIENT_PASSWORD = "WeimeiPatient#2026"


async def test_p1_07_wound_sessions_lists_active_then_closed_with_identity_and_rbac(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await login_headers(client, DOCTOR_USERNAME, DOCTOR_PASSWORD)
        patient = await login_headers(client, PATIENT_USERNAME, PATIENT_PASSWORD)
        patients = (await client.get("/api/v1/patients", headers=doctor)).json()
        wound = patients[0]["wounds"][0]
        old_active = wound["active_session"]
        old_id = int(old_active["id"])
        old_patch_sn = old_active["patch_sn"]
        old_device_uid = old_active["device_uid"]

        async with db_manager.sessionmaker() as session:
            spare = await session.scalar(select(Patch).where(Patch.patch_sn == "PATCH-WM-201"))
            assert spare is not None
            spare_id = int(spare.id)

        swapped = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doctor,
            json={
                "wound_id": wound["id"],
                "device_id": old_active["device_id"],
                "patch_id": spare_id,
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert swapped.status_code == 201, swapped.text
        new_id = int(swapped.json()["id"])
        new_patch_sn = swapped.json()["patch_sn"]

        response = await client.get(f"/api/v1/wounds/{wound['id']}/sessions", headers=doctor)
        assert response.status_code == 200, response.text
        sessions = response.json()
        assert [row["id"] for row in sessions] == [new_id, old_id]
        assert [row["status"] for row in sessions] == ["ACTIVE", "CLOSED"]
        assert sessions[0]["patch_sn"] == new_patch_sn
        assert sessions[1]["patch_sn"] == old_patch_sn
        assert sessions[1]["device_uid"] == old_device_uid
        assert sessions[1]["ended_at"] is not None
        assert sessions[1]["end_reason"] == "PATCH_CHANGE"
        required = {
            "id",
            "wound_id",
            "device_id",
            "patch_id",
            "patch_sn",
            "device_uid",
            "status",
            "started_at",
            "ended_at",
            "end_reason",
            "cumulative_lacs_release_pct",
            "is_simulated",
            "patch_lifecycle_status",
            "remaining_seconds",
            "effective_used_seconds",
            "shelf_life_hours",
            "server_time",
        }
        for row in sessions:
            assert required <= set(row)
            assert row["wound_id"] == wound["id"]
            assert row["device_uid"] == old_device_uid
            assert row["patch_sn"]
            assert row["patch_lifecycle_status"] in {
                "NORMAL",
                "EXPIRING_SOON",
                "CRITICAL",
                "EXPIRED",
            }

        own_wound_id = int(patients[3]["wounds"][0]["id"])
        permitted = await client.get(f"/api/v1/wounds/{own_wound_id}/sessions", headers=patient)
        assert permitted.status_code == 200, permitted.text
        assert all(row["wound_id"] == own_wound_id for row in permitted.json())
        denied = await client.get(f"/api/v1/wounds/{wound['id']}/sessions", headers=patient)
        assert denied.status_code == 403


async def test_p1_07_readings_default_isolates_mixed_session_and_keeps_pure_sim_demo(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await login_headers(client, DOCTOR_USERNAME, DOCTOR_PASSWORD)
        patients = (await client.get("/api/v1/patients", headers=doctor)).json()
        mixed = patients[0]["wounds"][0]
        mixed_sid = int(mixed["active_session"]["id"])
        mixed_wid = int(mixed["id"])
        pure = patients[1]["wounds"][0]
        pure_wid = int(pure["id"])

        now = now_mysql_naive().replace(microsecond=0)
        pipeline = TelemetryPipeline()
        real_resp = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=mixed["active_session"]["device_uid"],
                session_id=mixed_sid,
                data_source=DataSource.HARDWARE_WIFI,
                seq_no=1001,
                captured_at=now - timedelta(minutes=5),
                ph=6.75,
                ros=30.0,
                glucose=5.5,
                temp=36.5,
                conductivity=5.8,
            ),
        )
        assert real_resp.accepted and not real_resp.deduplicated

        default = await client.get(f"/api/v1/wounds/{mixed_wid}/readings", headers=doctor)
        assert default.status_code == 200, default.text
        rows = default.json()
        assert len(rows) == 1
        assert rows[0]["data_source"] == "HARDWARE_WIFI"
        assert rows[0]["id"] == real_resp.reading_id
        assert rows[0]["kinetics"] is not None

        included = await client.get(
            f"/api/v1/wounds/{mixed_wid}/readings?include_isolated_simulator=true",
            headers=doctor,
        )
        assert included.status_code == 200
        all_rows = included.json()
        assert len(all_rows) == 25
        assert {row["data_source"] for row in all_rows} == {"SIMULATOR", "HARDWARE_WIFI"}

        explicit_sim = await client.get(
            f"/api/v1/wounds/{mixed_wid}/readings?data_source=SIMULATOR",
            headers=doctor,
        )
        assert explicit_sim.status_code == 200
        sim_rows = explicit_sim.json()
        assert len(sim_rows) == 24
        assert {row["data_source"] for row in sim_rows} == {"SIMULATOR"}

        pure_response = await client.get(f"/api/v1/wounds/{pure_wid}/readings", headers=doctor)
        assert pure_response.status_code == 200, pure_response.text
        pure_rows = pure_response.json()
        assert len(pure_rows) == 24
        assert {row["data_source"] for row in pure_rows} == {"SIMULATOR"}
        assert any(row["kinetics"] is not None for row in pure_rows)


async def test_p1_07_readings_session_id_isolates_closed_history_and_own_kinetics(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doctor = await login_headers(client, DOCTOR_USERNAME, DOCTOR_PASSWORD)
        patients = (await client.get("/api/v1/patients", headers=doctor)).json()
        wound = patients[2]["wounds"][0]
        old_sid = int(wound["active_session"]["id"])
        wound_id = int(wound["id"])
        old_is_sim = wound["active_session"]["is_simulated"]
        assert old_is_sim is True

        async with db_manager.sessionmaker() as session:
            spare = await session.scalar(select(Patch).where(Patch.patch_sn == "PATCH-WM-202"))
            assert spare is not None
            spare_id = int(spare.id)
        swapped = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doctor,
            json={
                "wound_id": wound_id,
                "device_id": wound["active_session"]["device_id"],
                "patch_id": spare_id,
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert swapped.status_code == 201, swapped.text
        new_sid = int(swapped.json()["id"])
        device_uid = wound["active_session"]["device_uid"]
        new_started = now_mysql_naive().replace(microsecond=0) - timedelta(minutes=30)
        async with db_manager.sessionmaker() as session:
            new_ms = await session.get(MonitoringSession, new_sid)
            assert new_ms is not None
            new_ms.started_at = new_started
            await session.commit()

        pipeline = TelemetryPipeline()
        for seq_no, minutes in ((1, 10), (2, 20)):
            response = await ingest_once(
                db_manager,
                pipeline,
                make_envelope(
                    device_uid=device_uid,
                    session_id=new_sid,
                    data_source=DataSource.HARDWARE_BLE,
                    seq_no=seq_no,
                    captured_at=new_started + timedelta(minutes=minutes),
                    ph=6.75,
                    ros=30.0,
                    glucose=5.5,
                    temp=36.5,
                    conductivity=5.8,
                ),
            )
            assert response.accepted and not response.deduplicated

        old_response = await client.get(
            f"/api/v1/wounds/{wound_id}/readings?session_id={old_sid}", headers=doctor
        )
        assert old_response.status_code == 200, old_response.text
        old_rows = old_response.json()
        assert len(old_rows) == 24
        assert {row["session_id"] for row in old_rows} == {old_sid}
        assert {row["data_source"] for row in old_rows} == {"SIMULATOR"}
        assert any(row["kinetics"] is not None for row in old_rows)

        new_response = await client.get(
            f"/api/v1/wounds/{wound_id}/readings?session_id={new_sid}", headers=doctor
        )
        assert new_response.status_code == 200, new_response.text
        new_rows = new_response.json()
        assert len(new_rows) == 2
        assert {row["session_id"] for row in new_rows} == {new_sid}
        assert {row["data_source"] for row in new_rows} == {"HARDWARE_BLE"}
        assert all(row["kinetics"] is not None for row in new_rows)
        assert all(row["kinetics"]["session_id"] == new_sid for row in new_rows)

        combined = await client.get(f"/api/v1/wounds/{wound_id}/readings", headers=doctor)
        assert combined.status_code == 200, combined.text
        combined_rows = combined.json()
        assert len(combined_rows) == 26
        assert {row["session_id"] for row in combined_rows} == {old_sid, new_sid}

        foreign_wound = int(patients[0]["wounds"][0]["id"])
        foreign = await client.get(
            f"/api/v1/wounds/{foreign_wound}/readings?session_id={new_sid}", headers=doctor
        )
        assert foreign.status_code == 200
        assert foreign.json() == []

        wrong_session = await client.get(
            f"/api/v1/wounds/{wound_id}/readings?session_id={old_sid}&data_source=HARDWARE_BLE",
            headers=doctor,
        )
        assert wrong_session.status_code == 200
        assert wrong_session.json() == []
