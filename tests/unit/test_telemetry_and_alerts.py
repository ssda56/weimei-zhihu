"""Unit tests for 20B Hex CRC-16 parser, dedup, Kalman isolation, INVALID gate, simulator & SOS."""

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import Alert, KineticsAssessment, MonitoringSession, SensorReading
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.normalizer import DeviceKalmanBank
from app.services.telemetry.parser import (
    FRAME_SIZE,
    encode_hex20_frame,
    parse_hex20_frame,
    physical_to_raw_signals,
)


async def _auth_headers(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_kalman_filter_strictly_isolated_per_device() -> None:
    bank = DeviceKalmanBank()
    est_a1 = bank.filter_value(device_id=1, metric_key="ph", measurement=6.80)
    est_b1 = bank.filter_value(device_id=2, metric_key="ph", measurement=6.80)
    assert est_a1 == 6.80
    assert est_b1 == 6.80

    # Inject strong spike on device 1 only
    est_a2 = bank.filter_value(device_id=1, metric_key="ph", measurement=8.60)
    est_b2 = bank.filter_value(device_id=2, metric_key="ph", measurement=6.82)

    assert est_a2 > 7.4
    assert 6.79 <= est_b2 <= 6.83  # Device 2 completely unaffected by Device 1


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
