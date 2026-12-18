"""JSON ingestion and single-channel IDE regression tests against in-memory SQLite."""

import json
import math
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import require_doctor
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import KineticsAssessment, SensorReading
from app.schemas.telemetry import SimulatorInjectRequest
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters.sim_adapter import SCENARIO_PROFILES, SimulatorAdapter
from app.services.telemetry.parser import encode_hex20_frame, parse_hex20_frame
from app.services.telemetry.pipeline import TelemetryPipeline

UID = "ESP32-WM-102"
INGEST = "/api/v1/telemetry/ingest"
SIM = "/api/v1/simulator/inject"
BASE = dict(seq_no=0, ph_value=7, ros_umol=0.0, glucose_mmol=0.0, temp_c=36.6)
RAW = dict(raw_ph_ocp_mv=0.0, raw_glucose_na=0.0, raw_ros_dpv_na=0.0, raw_ide_impedance_ohm=0.0)


@pytest.fixture
async def api(test_settings: Settings, db_manager: DatabaseManager) -> FastAPI:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)
    app.dependency_overrides[require_doctor] = lambda: None
    return app


@pytest.fixture
async def client(api: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=api),
        base_url="http://test",
        headers={"content-type": "application/json"},
    ) as http:
        yield http


async def test_rejections_preserve_state(
    api: FastAPI, client: AsyncClient, db_manager: DatabaseManager
) -> None:
    good = dict(BASE, conductivity_ms=5.8)
    initial = await client.post(INGEST, json=dict(device_uid=UID, raw_json=dict(good, seq_no=501)))
    assert initial.status_code == 200, initial.text
    sid = initial.json()["session_id"]
    bank = api.state.telemetry_pipeline.normalizer.kalman_bank
    before = bank.snapshot_session(sid)
    assert before

    async def counts() -> tuple[int | None, int | None]:
        async with db_manager.sessionmaker() as db:
            return (
                await db.scalar(select(func.count()).select_from(SensorReading)),
                await db.scalar(select(func.count()).select_from(KineticsAssessment)),
            )

    original = await counts()
    invalid = [
        BASE,
        dict(BASE, conductivity_ms=None, humidity_pct=None),
        dict(RAW, seq_no=0),
        dict(RAW, seq_no=0, temp_c=36, raw_glucose_na=False),
    ]
    for field, values in {
        "seq_no": ["abc", "1", True, -1, 70000, 1.5, None],
        "battery_pct": [None, 101, -1, True, 0.0],
        "battery_mv": [None, -1, 65536, "10"],
        "session_id": [False, 0, 1.5],
        "ph_value": [math.nan, None, True, "7"],
        "temp_c": [math.inf, None],
        "humidity_pct": [-math.inf, False],
        "conductivity_ms": ["bad", 0, -1],
        "charging_state": [None, "BAD", 1],
        "mux_channel_health": [None, [], {"ph": "BROKEN"}, {"ros": 1}, {"unknown": "OK"}],
        "captured_at": [12345, [], "", "invalid"],
    }.items():
        invalid.extend({**good, field: value} for value in values)
    for payload in invalid:
        response = await client.post(
            INGEST, content=json.dumps(dict(device_uid=UID, raw_json=payload))
        )
        assert response.status_code == 422, (payload, response.text)
    for metrics in (
        {"humidity": 85, "conductivity": 5.8},
        {"humidity": math.nan},
        {"ph": math.inf},
        {"conductivity": 0},
        {"ros": True},
    ):
        response = await client.post(
            SIM, content=json.dumps(dict(device_uid=UID, custom_metrics=metrics))
        )
        assert response.status_code == 422, response.text
    assert await counts() == original
    assert bank.snapshot_session(sid) == before


@pytest.mark.parametrize(
    "ide,imp", [({"humidity_pct": 40}, 10 ** (120 / 31)), ({"conductivity_ms": 5.8}, 6500 / 5.8)]
)
async def test_json_zero_and_hex(client: AsyncClient, ide: dict[str, float], imp: float) -> None:
    payload = dict(
        BASE,
        **ide,
        battery_pct=0,
        battery_mv=0,
        charging_state="full",
        mux_channel_health={"ide": "ok"},
    )
    response = await client.post(INGEST, json=dict(device_uid=UID, raw_json=payload))
    assert response.status_code == 200, response.text
    body = response.json()
    frame = parse_hex20_frame(UID, body["raw_hex_frame"])
    assert frame.seq_no == frame.battery_pct == frame.battery_mv == 0
    assert frame.charging_state == "FULL"
    reading = body["reading"]
    assert reading["ros_umol"] == reading["glucose_mmol"] == 0
    assert reading["raw_ide_impedance_ohm"] == pytest.approx(imp)
    assert reading["humidity_pct"] == round(160 - 31 * math.log10(imp), 1)
    assert reading["conductivity_ms"] == round(6500 / imp, 2)
    raw = dict(RAW, seq_no=502, temp_c=36)
    assert (await client.post(INGEST, json=dict(device_uid=UID, raw_json=raw))).status_code == 200
    frame_hex = encode_hex20_frame(**dict(raw, seq_no=503, raw_ide_impedance_ohm=1100))
    assert len(bytes.fromhex(frame_hex)) == 20
    response = await client.post(
        INGEST, json=dict(device_uid=UID, payload_format="hex20", raw_hex=frame_hex)
    )
    assert response.status_code == 200 and response.json()["quality_status"] == "VALID"


async def test_simulated_ide(api: FastAPI, db_manager: DatabaseManager) -> None:
    async def inject(req: SimulatorInjectRequest, imp: int) -> None:
        # Independent first samples isolate calibration from subsequent Kalman smoothing.
        adapter = SimulatorAdapter(TelemetryPipeline())
        async with db_manager.sessionmaker() as db:
            result = await adapter.inject_once(db, req, add_jitter=False)
        async with db_manager.sessionmaker() as db:
            row = await db.get(SensorReading, result.reading_id)
            assert row is not None
            assert row.raw_ide_impedance_ohm == imp
            assert row.humidity_pct == round(160 - 31 * math.log10(imp), 1)
            assert row.conductivity_ms == round(6500 / imp, 2)

    for h in (40, 82):
        await inject(
            SimulatorInjectRequest(device_uid=UID, custom_metrics={"humidity": h}),
            round(10 ** ((160 - h) / 31)),
        )
    for control, imp in (("humidity", round(10 ** (75 / 31))), ("conductivity", round(6500 / 5.8))):
        await inject(
            SimulatorInjectRequest(
                device_uid=UID,
                custom_metrics={"humidity": 85, "conductivity": 5.8},
                ide_control=control,
            ),
            imp,
        )
    await inject(SimulatorInjectRequest(device_uid=UID, custom_metrics={"conductivity": 10}), 650)
    await inject(
        SimulatorInjectRequest(device_uid=UID, custom_metrics={"conductivity": 10, "humidity": 73}),
        650,
    )
    for scenario in (
        "NORMAL_HEALING",
        "BACTERIAL_INFECTION",
        "HYPERGLYCEMIA_STRESS",
        "PATCH_THERAPY_RESPONSE",
    ):
        profile = SCENARIO_PROFILES[scenario]
        impedance = 6500 / profile["conductivity"]
        assert profile["humidity"] == round(160 - 31 * math.log10(impedance), 1)
        await inject(SimulatorInjectRequest(device_uid=UID, scenario=scenario), round(impedance))
