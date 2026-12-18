"""Unit tests for 20B Hex CRC-16 parser, dedup, Kalman isolation, backfill, INVALID gate & SOS."""

import asyncio
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import (
    Alert,
    Base,
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patch,
    SensorReading,
    Wound,
)
from app.schemas.common import DataSource, QualityStatus
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry import pipeline as pipeline_module
from app.services.telemetry.adapters.ble_adapter import ingest_ble_relay
from app.services.telemetry.normalizer import DeviceKalmanBank, TelemetryNormalizer
from app.services.telemetry.parser import (
    FRAME_SIZE,
    encode_hex20_frame,
    parse_envelope,
    parse_hex20_frame,
    physical_to_raw_signals,
)
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope


async def _auth_headers(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_kalman_filter_strictly_isolated_per_session_with_lru() -> None:
    bank = DeviceKalmanBank(max_entries=3)
    est_s1_a = bank.filter_value(session_id=101, metric_key="ph", measurement=6.80)
    est_s2_a = bank.filter_value(session_id=102, metric_key="ph", measurement=6.80)
    assert est_s1_a == 6.80
    assert est_s2_a == 6.80

    # Inject strong spike on session 101 only; session 102 must remain completely unaffected
    est_s1_b = bank.filter_value(session_id=101, metric_key="ph", measurement=8.60)
    est_s2_b = bank.filter_value(session_id=102, metric_key="ph", measurement=6.82)

    assert est_s1_b > 7.4
    assert 6.79 <= est_s2_b <= 6.83
    assert bank.entry_count == 2

    # Exercise bounded LRU eviction: touch session 101, then add 2 new keys -> session 102 evicted
    bank.filter_value(session_id=101, metric_key="ph", measurement=8.50)
    bank.filter_value(session_id=103, metric_key="ph", measurement=7.00)
    bank.filter_value(session_id=104, metric_key="ph", measurement=7.10)
    assert bank.entry_count == 3
    assert bank.snapshot_session(102) == {}
    assert "ph" in bank.snapshot_session(101)


def test_hex20_frame_encode_decode_exact_size() -> None:
    raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
        ph_value=7.85,
        ros_umol=260.0,
        glucose_mmol=13.2,
        conductivity_ms=12.4,
    )
    hex_str = encode_hex20_frame(
        seq_no=512,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glu,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=37.62,
        battery_pct=84,
        battery_mv=3990,
        charging_state="CHARGING",
    )
    assert len(bytes.fromhex(hex_str)) == FRAME_SIZE
    parsed = parse_hex20_frame("ESP32-WM-101", hex_str)
    assert parsed.seq_no == 512
    assert parsed.temp_c == 37.62
    assert parsed.battery_pct == 84
    assert parsed.charging_state == "CHARGING"
    assert parsed.crc_verified is True


async def test_telemetry_hex20_crc422_dedup_and_invalid_gate(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")

        # 1. Valid 20B Hex CRC-16 ingest -> persisted & kinetics inferred
        raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
            ph_value=8.15,
            ros_umol=380.0,
            glucose_mmol=17.2,
            conductivity_ms=15.5,
        )
        valid_hex = encode_hex20_frame(
            seq_no=1001,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=raw_ide,
            temp_c=38.35,
            battery_pct=88,
            battery_mv=4030,
        )
        resp1 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-102",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": valid_hex,
            },
        )
        assert resp1.status_code == 200, resp1.text
        body1 = resp1.json()
        assert body1["deduplicated"] is False
        assert body1["quality_status"] == "VALID"
        assert body1["kinetics"] is not None
        assert body1["kinetics"]["model_version"] == "lacs-zfms-v1.0"
        assert body1["alerts_triggered"] >= 1

        # 2. Idempotent deduplication on identical (session_id, seq_no)
        resp_dup = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-102",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": valid_hex,
            },
        )
        assert resp_dup.status_code == 200
        assert resp_dup.json()["deduplicated"] is True
        assert resp_dup.json()["reading_id"] == body1["reading_id"]

        # 3. Corrupted CRC-16 frame MUST be rejected with HTTP 422
        bad_crc_hex = encode_hex20_frame(
            seq_no=1002,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=raw_ide,
            temp_c=36.5,
            corrupt_crc=True,
        )
        resp_bad = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-102",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": bad_crc_hex,
            },
        )
        assert resp_bad.status_code == 422

        # 4. INVALID reading (MUX OPEN + IDE fault) must NOT trigger alerts or kinetics
        async with db_manager.sessionmaker() as session:
            sess_obj = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == body1["session_id"])
            )
            assert sess_obj is not None
            cum_before = sess_obj.cumulative_lacs_release_pct
            alerts_before = int(
                (
                    await session.scalar(
                        select(func.count(Alert.id)).where(Alert.session_id == sess_obj.id)
                    )
                )
                or 0
            )
            kinetics_before = int(
                (
                    await session.scalar(
                        select(func.count(KineticsAssessment.id)).where(
                            KineticsAssessment.session_id == sess_obj.id
                        )
                    )
                )
                or 0
            )

        invalid_hex = encode_hex20_frame(
            seq_no=1003,
            raw_ph_ocp_mv=-280.0,  # pH > 11.5 out of physical bounds
            raw_glucose_na=400.0,
            raw_ros_dpv_na=900.0,
            raw_ide_impedance_ohm=62000.0,  # IDE fault
            temp_c=39.2,
            mux_channel_health={"glucose": "OK", "ros": "OK", "ph": "OPEN", "ide": "OPEN"},
        )
        resp_inv = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-102",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": invalid_hex,
            },
        )
        assert resp_inv.status_code == 200
        inv_body = resp_inv.json()
        assert inv_body["quality_status"] == "INVALID"
        assert inv_body["kinetics"] is None
        assert inv_body["alerts_triggered"] == 0

        async with db_manager.sessionmaker() as session:
            sess_after = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == body1["session_id"])
            )
            assert sess_after is not None
            assert sess_after.cumulative_lacs_release_pct == cum_before
            alerts_after = int(
                (
                    await session.scalar(
                        select(func.count(Alert.id)).where(Alert.session_id == sess_after.id)
                    )
                )
                or 0
            )
            kinetics_after = int(
                (
                    await session.scalar(
                        select(func.count(KineticsAssessment.id)).where(
                            KineticsAssessment.session_id == sess_after.id
                        )
                    )
                )
                or 0
            )
            assert alerts_after == alerts_before
            assert kinetics_after == kinetics_before

            # Confirm INVALID reading row IS preserved immutably in t_sensor_reading
            saved_inv = await session.scalar(
                select(SensorReading).where(SensorReading.id == inv_body["reading_id"])
            )
            assert saved_inv is not None and saved_inv.quality_status == "INVALID"


async def test_simulator_and_sos_acknowledgement_flow(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")
        pat_headers = await _auth_headers(client, "patient.li", "WeimeiPatient#2026")

        # Simulator SUSPECT injection
        sim_suspect = await client.post(
            "/api/v1/simulator/inject",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-103",
                "scenario": "BACTERIAL_INFECTION",
                "inject_suspect": True,
            },
        )
        assert sim_suspect.status_code == 200
        assert sim_suspect.json()["quality_status"] == "SUSPECT"

        # Simulator bad CRC injection -> HTTP 422
        sim_bad_crc = await client.post(
            "/api/v1/simulator/inject",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-103",
                "scenario": "NORMAL_HEALING",
                "inject_bad_crc": True,
            },
        )
        assert sim_bad_crc.status_code == 422

        # Patient SOS on own wound -> Doctor acknowledges & resolves
        pat_patients = (await client.get("/api/v1/patients", headers=pat_headers)).json()
        own_wound_id = pat_patients[0]["wounds"][0]["id"]

        sos_resp = await client.post(
            f"/api/v1/wounds/{own_wound_id}/sos",
            headers=pat_headers,
            json={"symptom_tags": ["剧烈疼痛", "发热"], "note": "贴片边缘出现渗液"},
        )
        assert sos_resp.status_code == 201
        sos_alert = sos_resp.json()
        assert sos_alert["alert_type"] == "SOS"
        assert sos_alert["severity"] == "CRITICAL"
        assert sos_alert["status"] == "OPEN"

        # Patient cannot acknowledge own alert (403)
        pat_ack = await client.patch(
            f"/api/v1/alerts/{sos_alert['id']}",
            headers=pat_headers,
            json={"status": "ACKNOWLEDGED"},
        )
        assert pat_ack.status_code == 403

        # Doctor acknowledges -> writes ack user_id, name, and timestamp
        ack_resp = await client.patch(
            f"/api/v1/alerts/{sos_alert['id']}",
            headers=doc_headers,
            json={"status": "ACKNOWLEDGED"},
        )
        assert ack_resp.status_code == 200
        acked = ack_resp.json()
        assert acked["status"] == "ACKNOWLEDGED"
        assert acked["acknowledged_by_user_id"] is not None
        assert acked["acknowledged_by_name"] == "林舒言 副主任医师"
        assert acked["acknowledged_at"] is not None

        # Doctor resolves -> writes resolved_at
        res_resp = await client.patch(
            f"/api/v1/alerts/{sos_alert['id']}",
            headers=doc_headers,
            json={"status": "RESOLVED"},
        )
        assert res_resp.status_code == 200
        assert res_resp.json()["resolved_at"] is not None

        # Readings endpoint supports hours/data_source filtering & joins kinetics
        readings_resp = await client.get(
            f"/api/v1/wounds/{own_wound_id}/readings?hours=48&data_source=SIMULATOR",
            headers=pat_headers,
        )
        assert readings_resp.status_code == 200
        readings = readings_resp.json()
        assert len(readings) >= 10
        assert all(r["data_source"] == "SIMULATOR" for r in readings)
        assert any(r["kinetics"] is not None for r in readings)

        # Simulator background stream start & graceful stop
        start_resp = await client.post(
            "/api/v1/simulator/stream",
            headers=doc_headers,
            json={
                "action": "start",
                "device_uid": "ESP32-WM-103",
                "scenario": "PATCH_THERAPY_RESPONSE",
                "interval_seconds": 3.0,
            },
        )
        assert start_resp.status_code == 200
        assert start_resp.json()["running"] is True
        stop_resp = await client.post(
            "/api/v1/simulator/stream",
            headers=doc_headers,
            json={"action": "stop", "device_uid": "ESP32-WM-103"},
        )
        assert stop_resp.status_code == 200
        assert stop_resp.json()["running"] is False


async def test_websocket_broker_rbac_filtering() -> None:
    from typing import Any

    from app.core.security import TokenPayload, UserRole
    from app.services.telemetry.consumers.broker import TelemetryBroker

    class _FakeWebSocket:
        def __init__(self) -> None:
            self.accepted = False
            self.sent: list[dict[str, Any]] = []

        async def accept(self) -> None:
            self.accepted = True

        async def send_json(self, data: dict[str, Any]) -> None:
            self.sent.append(data)

    broker = TelemetryBroker()
    ws_doc = _FakeWebSocket()
    ws_pat_own = _FakeWebSocket()
    ws_pat_other = _FakeWebSocket()

    await broker.connect(
        ws_doc,  # type: ignore[arg-type]
        TokenPayload(1, "dr.lin", "林医生", UserRole.DOCTOR, None),
    )
    await broker.connect(
        ws_pat_own,  # type: ignore[arg-type]
        TokenPayload(2, "patient.li", "李婉清", UserRole.PATIENT, 104),
    )
    await broker.connect(
        ws_pat_other,  # type: ignore[arg-type]
        TokenPayload(3, "patient.chen", "陈建国", UserRole.PATIENT, 101),
    )

    delivered = await broker.broadcast_event(
        event_type="alert_updated",
        patient_id=104,
        wound_id=4,
        payload={"status": "ACKNOWLEDGED"},
    )
    assert delivered == 2
    assert len(ws_doc.sent) == 1
    assert len(ws_pat_own.sent) == 1
    assert len(ws_pat_other.sent) == 0


async def test_offline_backfill_attribution_isolation_and_compat(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Verify P0-02: historical backfill attribution, fail-closed 409, isolation & live compat."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    # Attach a fake WS subscriber to confirm historical backfill never broadcasts live events.
    from app.core.security import TokenPayload, UserRole

    class _SpyWS:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def accept(self) -> None:
            pass

        async def send_json(self, data: dict[str, Any]) -> None:
            self.sent.append(data)

    spy_ws = _SpyWS()
    pipeline = TelemetryPipeline()
    await pipeline.broker.connect(
        spy_ws,  # type: ignore[arg-type]
        TokenPayload(1, "dr.lin", "林医生", UserRole.DOCTOR, None),
    )
    app.state.telemetry_pipeline = pipeline

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")

        patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        wound = patients[0]["wounds"][0]
        s1_info = wound["active_session"]
        assert s1_info is not None
        s1_id: int = s1_info["id"]
        device_uid: str = s1_info["device_uid"]
        other_device_uid: str = patients[1]["wounds"][0]["active_session"]["device_uid"]
        assert other_device_uid != device_uid

        # 1. Inject an extreme reading in S1 to prime S1's Kalman state before swapping patches
        raw_ph_inf, raw_glu_inf, raw_ros_inf, raw_ide_inf = physical_to_raw_signals(
            ph_value=8.35,
            ros_umol=430.0,
            glucose_mmol=18.0,
            conductivity_ms=16.0,
        )
        s1_live_hex = encode_hex20_frame(
            seq_no=2001,
            raw_ph_ocp_mv=raw_ph_inf,
            raw_glucose_na=raw_glu_inf,
            raw_ros_dpv_na=raw_ros_inf,
            raw_ide_impedance_ohm=raw_ide_inf,
            temp_c=38.6,
            battery_pct=85,
            battery_mv=4010,
        )
        r_s1 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s1_live_hex,
            },
        )
        assert r_s1.status_code == 200 and r_s1.json()["session_id"] == s1_id

        # 2. Swap patch on the same wound/device -> S1 CLOSED, S2 ACTIVE
        unused_patches = (
            await client.get("/api/v1/patches?status=UNUSED", headers=doc_headers)
        ).json()
        assert len(unused_patches) >= 1
        swap_resp = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound["id"],
                "device_id": s1_info["device_id"],
                "patch_id": unused_patches[0]["id"],
                "end_reason": "PATCH_CHANGE",
                "detail": "换片开启 S2",
            },
        )
        assert swap_resp.status_code == 201, swap_resp.text
        s2_id: int = swap_resp.json()["id"]

        # Create a clean 10-minute separation between S1.ended_at and S2.started_at
        # so we can also test an explicit session-less gap accurately.
        async with db_manager.sessionmaker() as session:
            s1_row = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == s1_id)
            )
            s2_row = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == s2_id)
            )
            assert s1_row is not None and s2_row is not None and s1_row.ended_at is not None
            s1_row.ended_at = s2_row.started_at - timedelta(minutes=10)
            s1_started_at = s1_row.started_at
            s1_ended_at = s1_row.ended_at
            s2_started_at = s2_row.started_at
            await session.commit()

        # 3. Scenario 3 (backward compat): live frame without session_id / captured_at -> S2
        #    Also proves per-session Kalman isolation: S2's first reading is NOT pulled toward
        #    S1's prior 8.35 pH spike!
        raw_ph_ok, raw_glu_ok, raw_ros_ok, raw_ide_ok = physical_to_raw_signals(
            ph_value=6.72,
            ros_umol=30.0,
            glucose_mmol=5.5,
            conductivity_ms=5.6,
        )
        s2_live_hex = encode_hex20_frame(
            seq_no=3001,
            raw_ph_ocp_mv=raw_ph_ok,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.4,
            battery_pct=96,
            battery_mv=4120,
        )
        r_s2 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s2_live_hex,
            },
        )
        assert r_s2.status_code == 200, r_s2.text
        s2_body = r_s2.json()
        assert s2_body["session_id"] == s2_id
        # First reading in S2 is initialized cleanly without S1's 8.35 pH bias
        assert 6.65 <= s2_body["reading"]["ph_value"] <= 6.80

        async with db_manager.sessionmaker() as session:
            s2_before = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == s2_id)
            )
            wound_before = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            dev_before = await session.scalar(
                select(Device).where(Device.device_uid == device_uid)
            )
            assert s2_before is not None and wound_before is not None and dev_before is not None
            s2_cum_before = s2_before.cumulative_lacs_release_pct
            wound_stage_before = wound_before.current_stage
            dev_last_seen_before = dev_before.last_seen_at
            dev_batt_before = dev_before.battery_pct
            assert wound_stage_before in {"PROLIFERATION", "REMODELING"}
            assert dev_batt_before == 96

        spy_count_before = len(spy_ws.sent)

        # 4. Scenario 1a (HTTP backfill without session_id, captured_at inside S1 window):
        #    Severe infection reading with low battery must land in S1 without polluting S2!
        backfill_ts_http = s1_ended_at - timedelta(minutes=30)
        s1_backfill_hex = encode_hex20_frame(
            seq_no=2002,
            raw_ph_ocp_mv=raw_ph_inf,
            raw_glucose_na=raw_glu_inf,
            raw_ros_dpv_na=raw_ros_inf,
            raw_ide_impedance_ohm=raw_ide_inf,
            temp_c=38.8,
            battery_pct=22,
            battery_mv=3520,
        )
        r_bf_http = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s1_backfill_hex,
                "captured_at": backfill_ts_http.isoformat(),
            },
        )
        assert r_bf_http.status_code == 200, r_bf_http.text
        bf_http_body = r_bf_http.json()
        assert bf_http_body["session_id"] == s1_id
        assert bf_http_body["deduplicated"] is False
        assert bf_http_body["kinetics"] is not None
        assert bf_http_body["alerts_triggered"] == 0
        assert bf_http_body["reading"]["recorded_at"] == backfill_ts_http.isoformat()

        # 5. Scenario 1b (BLE relay backfill with captured_at inside S1, aware UTC timestamp):
        backfill_ts_ble_naive = s1_ended_at - timedelta(minutes=20)
        backfill_ts_ble_aware_utc = backfill_ts_ble_naive.replace(tzinfo=UTC)
        s1_backfill_ble_hex = encode_hex20_frame(
            seq_no=2003,
            raw_ph_ocp_mv=raw_ph_inf,
            raw_glucose_na=raw_glu_inf,
            raw_ros_dpv_na=raw_ros_inf,
            raw_ide_impedance_ohm=raw_ide_inf,
            temp_c=38.7,
            battery_pct=19,
            battery_mv=3480,
        )
        async with db_manager.sessionmaker() as session:
            ble_res = await ingest_ble_relay(
                session,
                pipeline,
                device_uid=device_uid,
                raw_hex=s1_backfill_ble_hex,
                captured_at=backfill_ts_ble_aware_utc,
            )
            assert ble_res.session_id == s1_id
            assert ble_res.alerts_triggered == 0
            assert ble_res.reading is not None
            assert ble_res.reading.recorded_at == backfill_ts_ble_naive
            assert ble_res.reading.data_source == "HARDWARE_BLE"

        # Verify S2 state, wound stage, device live status, and WS stream were NOT polluted!
        assert len(spy_ws.sent) == spy_count_before
        async with db_manager.sessionmaker() as session:
            s2_after = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == s2_id)
            )
            wound_after = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            dev_after = await session.scalar(
                select(Device).where(Device.device_uid == device_uid)
            )
            assert s2_after is not None and wound_after is not None and dev_after is not None
            assert s2_after.cumulative_lacs_release_pct == s2_cum_before
            assert wound_after.current_stage == wound_stage_before
            assert dev_after.last_seen_at == dev_last_seen_before
            assert dev_after.battery_pct == dev_batt_before

        # 6. Scenario 2a: Explicit session_id=S1 with mismatched device_uid -> 409 Conflict
        mismatch_hex = encode_hex20_frame(
            seq_no=2004,
            raw_ph_ocp_mv=raw_ph_ok,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.5,
        )
        r_mismatch = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": other_device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": mismatch_hex,
                "session_id": s1_id,
                "captured_at": backfill_ts_http.isoformat(),
            },
        )
        assert r_mismatch.status_code == 409

        # 7. Scenario 2b: Explicit session_id=S1 with captured_at outside S1's window -> 409
        out_of_window_ts = s1_ended_at + timedelta(minutes=2)
        r_oob = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": mismatch_hex,
                "session_id": s1_id,
                "captured_at": out_of_window_ts.isoformat(),
            },
        )
        assert r_oob.status_code == 409

        # 8. Scenario 2c: Implicit backfill captured_at in the 10-min gap between S1 and S2 -> 409
        gap_ts = s1_ended_at + timedelta(minutes=5)
        assert gap_ts < s2_started_at - timedelta(seconds=5)
        r_gap = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": mismatch_hex,
                "captured_at": gap_ts.isoformat(),
            },
        )
        assert r_gap.status_code == 409
        assert "离线补传帧无法唯一确定所属监测会话" in r_gap.json()["detail"]

        # 9. Scenario 2d: Implicit backfill captured_at before all sessions -> 409 via BLE too
        before_all_ts = s1_started_at - timedelta(hours=2)
        async with db_manager.sessionmaker() as session:
            with pytest.raises(HTTPException) as exc_info:
                await ingest_ble_relay(
                    session,
                    pipeline,
                    device_uid=device_uid,
                    raw_hex=mismatch_hex,
                    captured_at=before_all_ts,
                )
            assert exc_info.value.status_code == 409

        # 10. Scenario 2e: Non-existent explicit session_id -> 404
        r_missing_sess = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": mismatch_hex,
                "session_id": 999999,
            },
        )
        assert r_missing_sess.status_code == 404


async def test_p0_03_whole_frame_invalid_zero_kalman_pollution(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """P0-03: Whole-frame INVALID must never initialize or update any metric's Kalman state."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    pipeline = TelemetryPipeline()
    app.state.telemetry_pipeline = pipeline

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")

        # 1. First frame on a fresh session is INVALID (pH OPEN) with in-range spike ROS=1000.
        raw_ph_ok, raw_glu_ok, raw_ros_spike, raw_ide_ok = physical_to_raw_signals(
            ph_value=6.80,
            ros_umol=1000.0,
            glucose_mmol=5.5,
            conductivity_ms=5.8,
        )
        invalid_spike_hex = encode_hex20_frame(
            seq_no=4001,
            raw_ph_ocp_mv=raw_ph_ok,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_spike,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.5,
            mux_channel_health={"glucose": "OK", "ros": "OK", "ph": "OPEN", "ide": "OK"},
        )
        resp_inv = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-104",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": invalid_spike_hex,
            },
        )
        assert resp_inv.status_code == 200, resp_inv.text
        inv_body = resp_inv.json()
        session_id: int = inv_body["session_id"]
        assert inv_body["quality_status"] == "INVALID"
        assert inv_body["alerts_triggered"] == 0
        assert inv_body["kinetics"] is None
        # Immutable DB row preserves raw ROS=1000.0 and independent 6-metric quality tags
        assert inv_body["reading"]["ros_umol"] == 1000.0
        assert inv_body["reading"]["metric_quality"]["ph"] == "INVALID"
        assert inv_body["reading"]["metric_quality"]["ros"] == "VALID"
        assert inv_body["reading"]["metric_quality"]["glucose"] == "VALID"
        # No Kalman state may have been initialized by the INVALID frame
        assert pipeline.normalizer.kalman_bank.snapshot_session(session_id) == {}

        # 2. Next normal frame with ROS=30.0 must initialize cleanly to 30.0 with zero alerts
        _, _, raw_ros_norm, _ = physical_to_raw_signals(
            ph_value=6.80,
            ros_umol=30.0,
            glucose_mmol=5.5,
            conductivity_ms=5.8,
        )
        normal_hex = encode_hex20_frame(
            seq_no=4002,
            raw_ph_ocp_mv=raw_ph_ok,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_norm,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.5,
        )
        resp_norm = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": "ESP32-WM-104",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": normal_hex,
            },
        )
        assert resp_norm.status_code == 200, resp_norm.text
        norm_body = resp_norm.json()
        assert norm_body["quality_status"] == "VALID"
        assert norm_body["reading"]["ros_umol"] == 30.0
        assert norm_body["alerts_triggered"] == 0

    # 3. Deterministic sequence equivalence: VALID -> INVALID -> VALID == VALID -> VALID
    from app.models.base import now_mysql_naive

    now = now_mysql_naive()
    norm_with_inv = TelemetryNormalizer(DeviceKalmanBank())
    norm_clean = TelemetryNormalizer(DeviceKalmanBank())

    def _make_env(seq_no: int, hex_str: str) -> RawTelemetryEnvelope:
        return RawTelemetryEnvelope(
            device_uid="ESP32-WM-104",
            data_source=DataSource.HARDWARE_WIFI,
            payload_format="hex20",
            raw_hex=hex_str,
            received_at=now,
        )

    v1_hex = encode_hex20_frame(
        seq_no=1,
        raw_ph_ocp_mv=raw_ph_ok,
        raw_glucose_na=raw_glu_ok,
        raw_ros_dpv_na=raw_ros_norm,
        raw_ide_impedance_ohm=raw_ide_ok,
        temp_c=36.5,
    )
    _, _, raw_ros_v2, _ = physical_to_raw_signals(
        ph_value=6.92,
        ros_umol=48.0,
        glucose_mmol=6.2,
        conductivity_ms=6.4,
    )
    raw_ph_v2, raw_glu_v2, _, raw_ide_v2 = physical_to_raw_signals(
        ph_value=6.92,
        ros_umol=48.0,
        glucose_mmol=6.2,
        conductivity_ms=6.4,
    )
    v2_hex = encode_hex20_frame(
        seq_no=3,
        raw_ph_ocp_mv=raw_ph_v2,
        raw_glucose_na=raw_glu_v2,
        raw_ros_dpv_na=raw_ros_v2,
        raw_ide_impedance_ohm=raw_ide_v2,
        temp_c=36.8,
    )

    # Sequence A: VALID(v1) -> INVALID(spike) -> VALID(v2)
    env_v1 = _make_env(1, v1_hex)
    env_inv = _make_env(2, invalid_spike_hex)
    env_v2 = _make_env(3, v2_hex)
    norm_with_inv.normalize(session_id=77, frame=parse_envelope(env_v1), envelope=env_v1)
    inv_reading, inv_candidates = norm_with_inv.normalize_with_candidate(
        session_id=77, frame=parse_envelope(env_inv), envelope=env_inv
    )
    assert inv_reading.quality_status == QualityStatus.INVALID
    assert inv_candidates == {}
    res_a = norm_with_inv.normalize(session_id=77, frame=parse_envelope(env_v2), envelope=env_v2)

    # Sequence B: VALID(v1) -> VALID(v2)
    norm_clean.normalize(session_id=77, frame=parse_envelope(env_v1), envelope=env_v1)
    res_b = norm_clean.normalize(session_id=77, frame=parse_envelope(env_v2), envelope=env_v2)

    assert res_a.ph_value == res_b.ph_value
    assert res_a.ros_umol == res_b.ros_umol
    assert res_a.glucose_mmol == res_b.glucose_mmol
    assert res_a.temp_c == res_b.temp_c
    assert res_a.humidity_pct == res_b.humidity_pct
    assert res_a.conductivity_ms == res_b.conductivity_ms
    snap_with_inv = norm_with_inv.kalman_bank.snapshot_session(77)
    snap_clean = norm_clean.kalman_bank.snapshot_session(77)
    assert snap_with_inv == snap_clean


async def test_p0_04_session_cleanup_cross_wound_rollback_and_multi_device_isolation(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """P0-04: Verify post-commit session reset, cross-wound reuse, 409 retention & isolation."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        session.add_all(
            [
                Patch(
                    patch_sn=f"WM-P004-2026-{i:03d}",
                    batch_no="B2026-P004",
                    patch_model="CHRONIC",
                    status="UNUSED",
                )
                for i in range(1, 4)
            ]
        )
        await session.commit()

    app = create_app(settings=test_settings, db=db_manager)
    pipeline = TelemetryPipeline()
    app.state.telemetry_pipeline = pipeline

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")
        patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        wound1 = patients[0]["wounds"][0]
        wound2 = patients[1]["wounds"][0]
        s1_info = wound1["active_session"]
        w2_sess_info = wound2["active_session"]
        assert s1_info is not None and w2_sess_info is not None
        s1_id: int = s1_info["id"]
        dev1_uid: str = s1_info["device_uid"]
        dev1_id: int = s1_info["device_id"]
        dev2_uid: str = w2_sess_info["device_uid"]
        in_use_patch_id: int = w2_sess_info["patch_id"]

        # 1. Record high pH=9.0 in S1
        raw_ph_9, raw_glu_ok, raw_ros_ok, raw_ide_ok = physical_to_raw_signals(
            ph_value=9.0,
            ros_umol=35.0,
            glucose_mmol=5.6,
            conductivity_ms=5.8,
        )
        s1_hex = encode_hex20_frame(
            seq_no=5001,
            raw_ph_ocp_mv=raw_ph_9,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.6,
        )
        r_s1 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": dev1_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s1_hex,
            },
        )
        assert r_s1.status_code == 200 and r_s1.json()["session_id"] == s1_id
        s1_snapshot_before = pipeline.normalizer.kalman_bank.snapshot_session(s1_id)
        assert s1_snapshot_before["ph"] == pytest.approx(9.0, abs=0.05)

        # 2. Failed patch swap (already IN_USE patch -> 409) MUST NOT clear S1 Kalman state!
        failed_swap = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound1["id"],
                "device_id": dev1_id,
                "patch_id": in_use_patch_id,
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert failed_swap.status_code == 409
        assert pipeline.normalizer.kalman_bank.snapshot_session(s1_id) == s1_snapshot_before

        # 3. Successful patch swap S1 -> S2 clears S1 state and initializes S2 cleanly at pH=7.00
        unused_patches = (
            await client.get("/api/v1/patches?status=UNUSED", headers=doc_headers)
        ).json()
        assert len(unused_patches) >= 2
        swap_s2 = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound1["id"],
                "device_id": dev1_id,
                "patch_id": unused_patches[0]["id"],
                "end_reason": "PATCH_CHANGE",
                "detail": "更换新贴片进入 S2",
            },
        )
        assert swap_s2.status_code == 201, swap_s2.text
        s2_id: int = swap_s2.json()["id"]
        assert pipeline.normalizer.kalman_bank.snapshot_session(s1_id) == {}

        raw_ph_7, _, _, _ = physical_to_raw_signals(
            ph_value=7.0,
            ros_umol=35.0,
            glucose_mmol=5.6,
            conductivity_ms=5.8,
        )
        s2_hex = encode_hex20_frame(
            seq_no=5002,
            raw_ph_ocp_mv=raw_ph_7,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.5,
        )
        r_s2 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": dev1_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s2_hex,
            },
        )
        assert r_s2.status_code == 200, r_s2.text
        assert r_s2.json()["session_id"] == s2_id
        assert r_s2.json()["reading"]["ph_value"] == 7.0
        assert r_s2.json()["alerts_triggered"] == 0

        # 4. Re-bind same reusable device dev1 to wound2 (new session S3) -> S2 cleared, no bleed
        #    Prime S2 with pH=9.0 first, then move dev1 to wound2.
        s2_spike_hex = encode_hex20_frame(
            seq_no=5003,
            raw_ph_ocp_mv=raw_ph_9,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.6,
        )
        assert (
            await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": dev1_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": s2_spike_hex,
                },
            )
        ).status_code == 200

        swap_s3 = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound2["id"],
                "device_id": dev1_id,
                "patch_id": unused_patches[1]["id"],
                "end_reason": "DEVICE_SWAP",
                "detail": "主控板换绑至创面 2",
            },
        )
        assert swap_s3.status_code == 201, swap_s3.text
        s3_id: int = swap_s3.json()["id"]
        assert pipeline.normalizer.kalman_bank.snapshot_session(s2_id) == {}

        s3_hex = encode_hex20_frame(
            seq_no=5004,
            raw_ph_ocp_mv=raw_ph_7,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.5,
        )
        r_s3 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": dev1_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": s3_hex,
            },
        )
        assert r_s3.status_code == 200 and r_s3.json()["session_id"] == s3_id
        assert r_s3.json()["reading"]["ph_value"] == 7.0

        # 5. Parallel multi-device ingest stays strictly isolated across different devices/sessions
        dev3_uid = patients[2]["wounds"][0]["active_session"]["device_uid"]
        dev4_uid = patients[3]["wounds"][0]["active_session"]["device_uid"]
        assert len({dev1_uid, dev2_uid, dev3_uid, dev4_uid}) == 4

        raw_ph_65, _, raw_ros_25, _ = physical_to_raw_signals(
            ph_value=6.5,
            ros_umol=25.0,
            glucose_mmol=5.2,
            conductivity_ms=5.5,
        )
        hex_dev3 = encode_hex20_frame(
            seq_no=5101,
            raw_ph_ocp_mv=raw_ph_9,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_ok,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=37.0,
        )
        hex_dev4 = encode_hex20_frame(
            seq_no=5101,
            raw_ph_ocp_mv=raw_ph_65,
            raw_glucose_na=raw_glu_ok,
            raw_ros_dpv_na=raw_ros_25,
            raw_ide_impedance_ohm=raw_ide_ok,
            temp_c=36.4,
        )
        r_d3, r_d4 = await asyncio.gather(
            client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": dev3_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": hex_dev3,
                },
            ),
            client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": dev4_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": hex_dev4,
                },
            ),
        )
        assert r_d3.status_code == 200 and r_d4.status_code == 200
        assert r_d3.json()["reading"]["ph_value"] == pytest.approx(9.0, abs=0.05)
        assert r_d4.json()["reading"]["ph_value"] == pytest.approx(6.5, abs=0.05)

    # 6. In-flight session lock defers reset safely until lock release without leaking lock entries
    pipeline.normalizer.kalman_bank.filter_value(session_id=999, metric_key="ph", measurement=8.8)
    async with pipeline._acquire_session_lock(999):
        pipeline.reset_closed_sessions([999])
        # Deferred while lock is held
        assert 999 in pipeline._pending_resets
    # Automatically flushed and lock table cleaned up on release
    assert pipeline.normalizer.kalman_bank.snapshot_session(999) == {}
    assert 999 not in pipeline._session_locks
    assert 999 not in pipeline._pending_resets


async def test_p1_02_tx_rollback_concurrent_dedup_and_broadcast_isolation(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-02: Verify DB rollback discards Kalman candidates, dedup updates once & WS error safe."""
    db_file = tmp_path / "p1_02_tx_consistency.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 10},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    file_db = DatabaseManager(settings=test_settings, engine=engine)
    try:
        await seed_demo_data_if_empty(file_db, test_settings)
        app = create_app(settings=test_settings, db=file_db)
        pipeline = TelemetryPipeline()
        app.state.telemetry_pipeline = pipeline

        raw_ph_ok, raw_glu_ok, raw_ros_30, raw_ide_ok = physical_to_raw_signals(
            ph_value=6.80,
            ros_umol=30.0,
            glucose_mmol=5.5,
            conductivity_ms=5.8,
        )
        _, _, raw_ros_1000, _ = physical_to_raw_signals(
            ph_value=6.80,
            ros_umol=1000.0,
            glucose_mmol=5.5,
            conductivity_ms=5.8,
        )

        def _hex_for(seq_no: int, raw_ros: float) -> str:
            return encode_hex20_frame(
                seq_no=seq_no,
                raw_ph_ocp_mv=raw_ph_ok,
                raw_glucose_na=raw_glu_ok,
                raw_ros_dpv_na=raw_ros,
                raw_ide_impedance_ohm=raw_ide_ok,
                temp_c=36.5,
            )

        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")
            device_uid = "ESP32-WM-104"

            # 1. Frame A (ROS=30.0) succeeds and initializes Kalman state to 30.0
            r_a = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6001, raw_ros_30),
                },
            )
            assert r_a.status_code == 200, r_a.text
            session_id: int = r_a.json()["session_id"]
            assert r_a.json()["reading"]["ros_umol"] == 30.0
            snap_after_a = dict(pipeline.normalizer.kalman_bank.snapshot_session(session_id))

            # 2. Frame B (ROS=1000.0) fails in persist_reading -> DB rolled back & Kalman intact
            orig_persist = pipeline_module.persist_reading

            async def _boom_persist(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("simulated DB persist failure")

            monkeypatch.setattr(pipeline_module, "persist_reading", _boom_persist)
            r_b_persist = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6002, raw_ros_1000),
                },
            )
            assert r_b_persist.status_code == 500
            monkeypatch.setattr(pipeline_module, "persist_reading", orig_persist)
            assert pipeline.normalizer.kalman_bank.snapshot_session(session_id) == snap_after_a

            # 3. Frame B2 (ROS=1000.0) fails in run_kinetics_assessment -> rolled back & intact
            orig_kinetics = pipeline_module.run_kinetics_assessment

            async def _boom_kinetics(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("simulated kinetics failure")

            monkeypatch.setattr(pipeline_module, "run_kinetics_assessment", _boom_kinetics)
            r_b_kin = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6003, raw_ros_1000),
                },
            )
            assert r_b_kin.status_code == 500
            monkeypatch.setattr(pipeline_module, "run_kinetics_assessment", orig_kinetics)
            assert pipeline.normalizer.kalman_bank.snapshot_session(session_id) == snap_after_a

            # 4. Frame B3 (ROS=1000.0) fails in evaluate_alerts -> rolled back & Kalman intact
            orig_alerts = pipeline_module.evaluate_alerts

            async def _boom_alerts(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("simulated alert engine failure")

            monkeypatch.setattr(pipeline_module, "evaluate_alerts", _boom_alerts)
            r_b_alert = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6004, raw_ros_1000),
                },
            )
            assert r_b_alert.status_code == 500
            monkeypatch.setattr(pipeline_module, "evaluate_alerts", orig_alerts)
            assert pipeline.normalizer.kalman_bank.snapshot_session(session_id) == snap_after_a

            # Confirm none of the failed frames were committed to DB
            async with file_db.sessionmaker() as session:
                failed_cnt = int(
                    (
                        await session.scalar(
                            select(func.count(SensorReading.id)).where(
                                SensorReading.session_id == session_id,
                                SensorReading.seq_no.in_([6002, 6003, 6004]),
                            )
                        )
                    )
                    or 0
                )
                assert failed_cnt == 0

            # 5. Frame C (ROS=30.0) MUST still filter to 30.0 (zero pollution from failed frames)
            r_c = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6005, raw_ros_30),
                },
            )
            assert r_c.status_code == 200, r_c.text
            assert r_c.json()["reading"]["ros_umol"] == 30.0

            # 6. Concurrent duplicate frames with same (session_id, seq_no) update Kalman ONCE
            _, _, raw_ros_200, _ = physical_to_raw_signals(
                ph_value=6.80,
                ros_umol=200.0,
                glucose_mmol=5.5,
                conductivity_ms=5.8,
            )
            # Compute expected exact single-update ROS estimate on a reference Kalman bank
            ref_bank = DeviceKalmanBank()
            ref_bank.filter_value(session_id, "ros", 30.0)
            ref_bank.filter_value(session_id, "ros", 30.0)
            expected_single_update = round(ref_bank.filter_value(session_id, "ros", 200.0), 1)
            expected_double_update = round(ref_bank.filter_value(session_id, "ros", 200.0), 1)
            assert expected_single_update != expected_double_update

            dup_hex = _hex_for(6006, raw_ros_200)
            dup_resps = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/telemetry/ingest",
                        headers=doc_headers,
                        json={
                            "device_uid": device_uid,
                            "data_source": "HARDWARE_WIFI",
                            "payload_format": "hex20",
                            "raw_hex": dup_hex,
                        },
                    )
                    for _ in range(4)
                ]
            )
            assert all(r.status_code == 200 for r in dup_resps)
            dedup_flags = [r.json()["deduplicated"] for r in dup_resps]
            assert dedup_flags.count(False) == 1
            assert dedup_flags.count(True) == 3

            # Verify Kalman bank was updated strictly once (not 4 times!)
            actual_ros_state = round(
                pipeline.normalizer.kalman_bank.snapshot_session(session_id)["ros"], 1
            )
            assert actual_ros_state == expected_single_update
            assert pipeline._session_locks == {}

            # 7. Post-commit WebSocket broadcast failure must NOT roll back DB or Kalman state
            async def _boom_broadcast(*args: Any, **kwargs: Any) -> int:
                raise RuntimeError("simulated websocket broadcast failure")

            monkeypatch.setattr(pipeline.broker, "broadcast_event", _boom_broadcast)
            _, _, raw_ros_80, _ = physical_to_raw_signals(
                ph_value=6.80,
                ros_umol=80.0,
                glucose_mmol=5.5,
                conductivity_ms=5.8,
            )
            r_ws_fail = await client.post(
                "/api/v1/telemetry/ingest",
                headers=doc_headers,
                json={
                    "device_uid": device_uid,
                    "data_source": "HARDWARE_WIFI",
                    "payload_format": "hex20",
                    "raw_hex": _hex_for(6007, raw_ros_80),
                },
            )
            assert r_ws_fail.status_code == 200, r_ws_fail.text
            ws_body = r_ws_fail.json()
            assert ws_body["accepted"] is True
            # DB row is committed and persisted
            async with file_db.sessionmaker() as session:
                saved = await session.scalar(
                    select(SensorReading).where(SensorReading.id == ws_body["reading_id"])
                )
                assert saved is not None and saved.seq_no == 6007
            # Kalman state moved toward 80.0 (published and NOT rolled back)
            ros_after_ws_fail = pipeline.normalizer.kalman_bank.snapshot_session(session_id)["ros"]
            assert ros_after_ws_fail < actual_ros_state
            assert round(ros_after_ws_fail, 1) == ws_body["reading"]["ros_umol"]
            assert pipeline._session_locks == {}
    finally:
        await file_db.close()
