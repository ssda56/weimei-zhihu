"""Offline unit tests for P0-07: nullable AI report infection_risk_score & migration 0003."""

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from alembic import command
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import (
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patch,
    Patient,
    SensorReading,
    Wound,
)
from app.models.base import now_mysql_naive
from app.services.ai import healing_service
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals


async def _doctor_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_p0_07_new_wound_without_telemetry_has_null_risk_score(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 1: Brand-new patient/wound with zero telemetry -> risk_score is None."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _doctor_headers(client)

        pat_resp = await client.post(
            "/api/v1/patients",
            headers=headers,
            json={
                "patient_code": "PAT-P007-EMPTY",
                "name": "无遥测测试患者",
                "age": 60,
                "gender": "男",
                "ward": "骨科",
                "baseline_glucose": 6.2,
                "attending_doctor": "林舒言",
                "care_mode": "CLINICAL",
            },
        )
        assert pat_resp.status_code == 201, pat_resp.text
        pat_id: int = pat_resp.json()["id"]

        wound_resp = await client.post(
            f"/api/v1/patients/{pat_id}/wounds",
            headers=headers,
            json={
                "wound_code": "WD-P007-EMPTY",
                "wound_type": "POST_OP_SSI",
                "wound_site": "左膝切口",
                "initial_area_cm2": 4.5,
                "current_stage": "INFLAMMATION",
            },
        )
        assert wound_resp.status_code == 201, wound_resp.text
        wound_id: int = wound_resp.json()["id"]

        gen_resp = await client.post(f"/api/v1/ai/reports/{wound_id}", headers=headers)
        assert gen_resp.status_code == 201, gen_resp.text
        body = gen_resp.json()
        assert body["infection_risk_score"] is None
        assert body["risk_score_model_version"] is None
        assert body["risk_score_assessed_at"] is None
        assert body["risk_score_unavailable_reason"]
        assert "暂不可用" in body["risk_score_unavailable_reason"]

        # Historical query returns exact same None + unavailable reason
        list_resp = await client.get(f"/api/v1/ai/reports/{wound_id}", headers=headers)
        assert list_resp.status_code == 200, list_resp.text
        reports = list_resp.json()
        assert len(reports) == 1
        assert reports[0]["infection_risk_score"] is None
        assert reports[0]["risk_score_unavailable_reason"] == body["risk_score_unavailable_reason"]


async def test_p0_07_only_invalid_readings_yields_null_risk_score_and_insufficient(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 2: Wound with ONLY INVALID readings -> risk_score is None & insufficient."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)

    async with db_manager.sessionmaker() as session:
        patient = Patient(
            patient_code="PAT-P007-INV",
            name="无效帧测试患者",
            age=55,
            gender="女",
            ward="内分泌科",
            baseline_glucose=7.1,
            attending_doctor="林舒言",
        )
        session.add(patient)
        await session.flush()

        wound = Wound(
            patient_id=patient.id,
            wound_code="WD-P007-INV",
            wound_type="DIABETIC_FOOT",
            wound_site="左足背",
            initial_area_cm2=5.0,
            current_stage="INFLAMMATION",
            onset_date=now - timedelta(days=5),
        )
        device = Device(
            device_uid="ESP32-P007-INV",
            firmware_version="v2.4.1-MXene",
            comm_mode="WIFI_MQTT",
        )
        patch = Patch(
            patch_sn="PATCH-P007-INV",
            batch_no="B2026-P007",
            patch_model="CHRONIC",
            status="IN_USE",
        )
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
        await session.commit()
        wound_id = wound.id
        device_uid = device.device_uid

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _doctor_headers(client)

        raw_ph, raw_glu, raw_ros, _ = physical_to_raw_signals(
            ph_value=7.0, ros_umol=40.0, glucose_mmol=6.0, conductivity_ms=6.0
        )
        invalid_hex = encode_hex20_frame(
            seq_no=1,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=62000.0,
            temp_c=36.6,
            mux_channel_health={"glucose": "OK", "ros": "OK", "ph": "OPEN", "ide": "OPEN"},
        )
        ing = await client.post(
            "/api/v1/telemetry/ingest",
            headers=headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": invalid_hex,
            },
        )
        assert ing.status_code == 200 and ing.json()["quality_status"] == "INVALID"

        rep_resp = await client.post(f"/api/v1/ai/reports/{wound_id}", headers=headers)
        assert rep_resp.status_code == 201, rep_resp.text
        rep = rep_resp.json()
        assert rep["infection_risk_score"] is None
        assert rep["verification_status"] == "insufficient_evidence"
        assert rep["risk_score_unavailable_reason"] is not None


async def test_p0_07_after_patch_swap_new_empty_session_has_null_risk_score(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 3: Patch swap opens fresh ACTIVE session with 0 readings -> risk_score is None."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _doctor_headers(client)
        patients = (await client.get("/api/v1/patients", headers=headers)).json()
        wound = patients[0]["wounds"][0]
        old_sess = wound["active_session"]
        unused = (await client.get("/api/v1/patches?status=UNUSED", headers=headers)).json()
        assert len(unused) >= 1

        swap = await client.post(
            "/api/v1/monitoring-sessions",
            headers=headers,
            json={
                "wound_id": wound["id"],
                "device_id": old_sess["device_id"],
                "patch_id": unused[0]["id"],
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert swap.status_code == 201, swap.text
        new_sid: int = swap.json()["id"]

        rep_resp = await client.post(f"/api/v1/ai/reports/{wound['id']}", headers=headers)
        assert rep_resp.status_code == 201, rep_resp.text
        rep = rep_resp.json()
        assert rep["session_id"] == new_sid
        assert rep["infection_risk_score"] is None
        assert rep["risk_score_unavailable_reason"] is not None


async def test_p0_07_legitimate_score_15_and_zero_preserved_with_provenance_meta(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 4: Real score 15 and legitimate score 0 are both preserved with metadata."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)

    async with db_manager.sessionmaker() as session:
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        wound = wounds[3]
        active = await session.scalar(
            select(MonitoringSession).where(
                MonitoringSession.wound_id == wound.id,
                MonitoringSession.status == "ACTIVE",
            )
        )
        assert active is not None
        latest_reading = await session.scalar(
            select(SensorReading)
            .where(SensorReading.session_id == active.id)
            .order_by(SensorReading.recorded_at.desc(), SensorReading.id.desc())
            .limit(1)
        )
        assert latest_reading is not None

        # Insert an explicit legitimate 15-point kinetics assessment at latest timestamp
        assessed_15 = now + timedelta(minutes=5)
        kin_15 = KineticsAssessment(
            reading_id=latest_reading.id,
            session_id=active.id,
            model_version="lacs-zfms-v1.0",
            lacs_release_rate_pct=31.2,
            zfms_pod_activity=26.0,
            zfms_sod_activity=84.0,
            wound_stage="REMODELING",
            risk_score=15,
            assessed_at=assessed_15,
        )
        session.add(kin_15)
        await session.commit()
        wound_id = wound.id

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _doctor_headers(client)

        # 1. Legitimate 15-point assessment preserved verbatim with model_version & assessed_at
        rep_15 = await client.post(f"/api/v1/ai/reports/{wound_id}", headers=headers)
        assert rep_15.status_code == 201, rep_15.text
        b15 = rep_15.json()
        assert b15["infection_risk_score"] == 15
        assert b15["risk_score_model_version"] == "lacs-zfms-v1.0"
        assert b15["risk_score_assessed_at"] == assessed_15.isoformat()
        assert b15["risk_score_unavailable_reason"] is None

        # 2. Legitimate 0-point assessment (falsy int!) MUST be preserved as 0, never None or 15
        assessed_0 = now + timedelta(minutes=10)
        orig_analyze = healing_service.analyze_wound_healing

        async def _mock_zero_risk(*args: Any, **kwargs: Any) -> Any:
            res = await orig_analyze(*args, **kwargs)
            return res.model_copy(
                update={
                    "latest_risk_score": 0,
                    "model_version": "lacs-zfms-v1.0",
                    "latest_kinetics_assessed_at": assessed_0,
                }
            )

        from app.services.ai import orchestrator as orch_mod

        monkeypatch.setattr(orch_mod, "analyze_wound_healing", _mock_zero_risk)

        rep_0 = await client.post(f"/api/v1/ai/reports/{wound_id}", headers=headers)
        assert rep_0.status_code == 201, rep_0.text
        b0 = rep_0.json()
        assert b0["infection_risk_score"] == 0
        assert b0["risk_score_model_version"] == "lacs-zfms-v1.0"
        assert b0["risk_score_assessed_at"] == assessed_0.isoformat()
        assert b0["risk_score_unavailable_reason"] is None

        # Historical GET also preserves both 0 and 15 accurately
        hist = (await client.get(f"/api/v1/ai/reports/{wound_id}", headers=headers)).json()
        assert hist[0]["infection_risk_score"] == 0
        assert hist[0]["risk_score_assessed_at"] == assessed_0.isoformat()
        assert hist[1]["infection_risk_score"] == 15
        assert hist[1]["risk_score_assessed_at"] == assessed_15.isoformat()


def test_p0_07_alembic_0003_upgrades_cleanly_and_preserves_historical_15(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 5: Alembic 0003 upgrades SQLite to nullable and preserves existing 15-score rows."""
    db_file = tmp_path / "alembic_0003_test.db"
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_PATH", str(db_file))

    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        repo_root = Path(__file__).resolve().parents[2]
        alembic_cfg = Config(str(repo_root / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(repo_root / "alembic"))

        # 1. Upgrade to 0002 first and insert a legitimate 15-point historical report
        command.upgrade(alembic_cfg, "0002_session_active_uniqueness")
        conn = sqlite3.connect(db_file)
        try:
            conn.execute(
                "INSERT INTO t_patient (id, patient_code, name, age, gender, ward, "
                "baseline_glucose, attending_doctor, care_mode, status, notes, "
                "created_at, updated_at) VALUES "
                "(1, 'P-MIG', '迁移测试', 50, '男', '外科', 6.0, '林医生', 'CLINICAL', "
                "'ACTIVE', '', '2026-12-18 10:00:00', '2026-12-18 10:00:00')"
            )
            conn.execute(
                "INSERT INTO t_wound (id, patient_id, wound_code, wound_type, wound_site, "
                "initial_area_cm2, current_stage, status, onset_date, notes, created_at) VALUES "
                "(1, 1, 'W-MIG', 'POST_OP_SSI', '右前臂', 4.0, 'REMODELING', 'ACTIVE', "
                "'2026-12-10 10:00:00', '', '2026-12-18 10:00:00')"
            )
            conn.execute(
                "INSERT INTO t_ai_report (id, wound_id, session_id, wound_stage, "
                "infection_risk_score, predicted_healing_days, lacs_release_advice, "
                "verification_status, summary_md, charts_json, verification_json, "
                "citations_json, model_used, created_at) VALUES "
                "(1, 1, NULL, 'REMODELING', 15, NULL, '常规随访', 'passed', '历史15分报告', "
                "'[]', '{}', '[]', 'local', '2026-12-18 10:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        # 2. Upgrade to head (0003): must preserve row id=1 (score=15) AND allow NULL inserts
        command.upgrade(alembic_cfg, "head")
        conn = sqlite3.connect(db_file)
        try:
            existing_score = conn.execute(
                "SELECT infection_risk_score FROM t_ai_report WHERE id = 1"
            ).fetchone()
            assert existing_score == (15,)

            conn.execute(
                "INSERT INTO t_ai_report (id, wound_id, session_id, wound_stage, "
                "infection_risk_score, predicted_healing_days, lacs_release_advice, "
                "verification_status, summary_md, charts_json, verification_json, "
                "citations_json, model_used, created_at) VALUES "
                "(2, 1, NULL, 'INFLAMMATION', NULL, NULL, '暂无动力学', "
                "'insufficient_evidence', '无动力学报告', '[]', '{}', '[]', 'local', "
                "'2026-12-18 11:00:00')"
            )
            conn.commit()
            null_score = conn.execute(
                "SELECT infection_risk_score FROM t_ai_report WHERE id = 2"
            ).fetchone()
            assert null_score == (None,)
        finally:
            conn.close()
    finally:
        get_settings.cache_clear()
