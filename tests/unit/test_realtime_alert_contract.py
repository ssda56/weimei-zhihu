"""End-to-end contract tests for realtime alert pushes and clinician acknowledgement."""

from typing import Any

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.consumers.broker import TelemetryBroker
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals
from app.services.telemetry.pipeline import TelemetryPipeline


class _RecordingBroker(TelemetryBroker):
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
    ) -> int:
        self.events.append(
            {
                "event_type": event_type,
                "patient_id": patient_id,
                "wound_id": wound_id,
                "payload": payload,
            }
        )
        return 1


async def test_realtime_threshold_alert_matches_rest_and_can_be_acknowledged(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """A fresh push must carry the persisted identity and work with PATCH /alerts/{id}."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    broker = _RecordingBroker()
    pipeline = TelemetryPipeline(broker=broker)
    app = create_app(settings=test_settings, db=db_manager)
    app.state.telemetry_pipeline = pipeline

    raw_ph, raw_glucose, raw_ros, raw_ide = physical_to_raw_signals(
        ph_value=6.80,
        glucose_mmol=17.2,
        ros_umol=200.0,
        conductivity_ms=12.0,
    )
    frame = encode_hex20_frame(
        seq_no=5001,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glucose,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=36.5,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        ingested = await client.post(
            "/api/v1/telemetry/ingest",
            headers=headers,
            json={
                "device_uid": "ESP32-WM-101",
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": frame,
            },
        )
        assert ingested.status_code == 200, ingested.text
        assert ingested.json()["alerts_triggered"] >= 1

        live_events = [
            event
            for event in broker.events
            if event["event_type"] == "alert"
            and event["payload"].get("metric_name") == "glucose"
            and event["payload"].get("severity") == "CRITICAL"
        ]
        assert live_events, broker.events
        pushed = live_events[0]["payload"]
        assert isinstance(pushed["id"], int) and pushed["id"] > 0
        assert "alert_id" not in pushed
        assert pushed["patient_name"] == "陈建国"
        assert pushed["patient_code"] == "PT-2026-101"
        assert pushed["wound_site"] == "左足底第一跖骨"
        assert pushed["threshold_desc"] == "≥ 16.5 mmol/L"
        assert pushed["recommendation"]
        assert pushed["metric_value"] == "17.20 mmol/L"
        assert pushed["status"] == "OPEN"

        listed = await client.get("/api/v1/alerts", headers=headers)
        assert listed.status_code == 200
        rest_alerts = listed.json()
        assert pushed in rest_alerts

        # The id parsed from the WebSocket payload is the persisted alert id, not a
        # phantom zero, and the real clinician acknowledgement endpoint accepts it.
        acknowledged = await client.patch(
            f"/api/v1/alerts/{pushed['id']}",
            headers=headers,
            json={"status": "ACKNOWLEDGED"},
        )
        assert acknowledged.status_code == 200, acknowledged.text
        ack_body = acknowledged.json()
        assert ack_body["id"] == pushed["id"]
        assert ack_body["status"] == "ACKNOWLEDGED"
        assert ack_body["acknowledged_by_name"] == "林舒言 副主任医师"
        assert ack_body["acknowledged_at"] is not None

        updated_events = [
            event for event in broker.events if event["event_type"] == "alert_updated"
        ]
        assert updated_events[-1]["payload"] == ack_body
