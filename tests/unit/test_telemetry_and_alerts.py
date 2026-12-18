"""Unit tests for 20B Hex CRC-16 parser, dedup, Kalman isolation, backfill, INVALID gate & SOS."""

from datetime import UTC, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import Alert, Device, KineticsAssessment, MonitoringSession, SensorReading, Wound
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters.ble_adapter import ingest_ble_relay
from app.services.telemetry.normalizer import DeviceKalmanBank
from app.services.telemetry.parser import (
    FRAME_SIZE,
    encode_hex20_frame,
    parse_hex20_frame,
    physical_to_raw_signals,
)
from app.services.telemetry.pipeline import TelemetryPipeline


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
