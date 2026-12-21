"""Sequence generations, UTC+08 wall time, observation windows and migration safety."""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import (
    CareEvent,
    KineticsAssessment,
    MonitoringSession,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models.base import MYSQL_TZ, now_mysql_naive
from app.schemas.clinical import WoundCreateRequest
from app.schemas.common import DataSource
from app.schemas.telemetry import SimulatorInjectRequest, TelemetryIngestResponse
from app.services.ai.healing_service import analyze_wound_healing
from app.services.ai.trend_service import analyze_wound_trends
from app.services.clinical_service import _build_wound_summary
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters.mqtt_adapter import MqttTelemetryAdapter
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
from app.services.telemetry.consumers.analytics import resolve_wound_current_stage
from app.services.telemetry.parser import encode_hex20_frame
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope

UID = "ESP32-WM-102"
INGEST = "/api/v1/telemetry/ingest"
PHYSICAL = dict(ph_value=7, ros_umol=30, glucose_mmol=5, temp_c=36, conductivity_ms=6)


@pytest.fixture
async def seeded(db_manager: DatabaseManager, test_settings: Settings) -> DatabaseManager:
    await seed_demo_data_if_empty(db_manager, test_settings)
    return db_manager


def hex_frame(seq_no: int, signal: int = 20) -> str:
    return encode_hex20_frame(
        seq_no=seq_no,
        raw_ph_ocp_mv=signal,
        raw_glucose_na=70,
        raw_ros_dpv_na=70,
        raw_ide_impedance_ohm=1000,
        temp_c=36,
    )


async def test_wrap_simulator_and_concurrent_replay(seeded: DatabaseManager) -> None:
    pipeline = TelemetryPipeline()
    simulator = SimulatorAdapter(pipeline)

    async def send(seq: int, uid: str = UID) -> TelemetryIngestResponse:
        async with seeded.sessionmaker() as db:
            return await pipeline.ingest(
                db,
                RawTelemetryEnvelope(
                    device_uid=uid,
                    data_source=DataSource.HARDWARE_WIFI,
                    payload_format="hex20",
                    raw_hex=hex_frame(seq),
                ),
            )

    first = await send(65534)
    last = await send(65535)
    assert not first.deduplicated and not last.deduplicated
    sid = last.session_id
    async with seeded.sessionmaker() as db:
        # Seeded SIMULATOR rows 1..24 own the simulator stream; hardware seq numbers do not
        # participate in the simulator's next-sequence decision any more.
        assert await simulator._next_seq_no(db, sid) == 25
    results = await asyncio.gather(send(0), send(0), send(0))
    assert sum(not r.deduplicated for r in results) == 1
    assert len({r.reading_id for r in results}) == 1
    async with seeded.sessionmaker() as db:
        assert await simulator._next_seq_no(db, sid) == 25
        one = await simulator.inject_once(
            db, SimulatorInjectRequest(device_uid=UID), add_jitter=False
        )
        assert not one.deduplicated and one.seq_no == 25
        assert await simulator._next_seq_no(db, sid) == 26
        rows = (
            await db.execute(
                select(SensorReading.seq_no, SensorReading.seq_epoch)
                .where(SensorReading.session_id == sid, SensorReading.id >= first.reading_id)
                .order_by(SensorReading.id)
            )
        ).all()
        assert rows == [(65534, 0), (65535, 0), (0, 1), (25, 0)]
    other = await send(0, "ESP32-WM-103")
    assert other.session_id != sid
    async with seeded.sessionmaker() as db:
        row = await db.get(SensorReading, other.reading_id)
        assert row is not None and row.seq_epoch == 0


async def test_restart_and_historical_replay(seeded: DatabaseManager) -> None:
    pipeline = TelemetryPipeline()
    start = now_mysql_naive() - timedelta(seconds=30)

    async def send(
        seq: int, offset: int, signal: int = 20, epoch: int | None = None
    ) -> TelemetryIngestResponse:
        async with seeded.sessionmaker() as db:
            return await pipeline.ingest(
                db,
                RawTelemetryEnvelope(
                    device_uid=UID,
                    data_source=DataSource.HARDWARE_WIFI,
                    payload_format="hex20",
                    raw_hex=hex_frame(seq, signal),
                    boot_epoch=epoch,
                    captured_at=start + timedelta(seconds=offset),
                ),
            )

    original = await send(1, 0, epoch=4)
    assert not (await send(300, 5)).deduplicated
    reboot = await send(1, 10, 25)
    second = await send(2, 11)
    assert not reboot.deduplicated and not second.deduplicated
    for offset, signal in [(0, 20), (0, 22), (18, 20)]:
        replay = await send(1, offset, signal)
        assert replay.deduplicated and replay.reading_id == original.reading_id
    assert (await send(1, 25, 23, 4)).reading_id == original.reading_id
    async with seeded.sessionmaker() as db:
        assert list(
            await db.scalars(
                select(SensorReading.seq_epoch).where(
                    SensorReading.id.in_([reboot.reading_id, second.reading_id])
                )
            )
        ) == [5, 5]

    # Wrap with a low counter already present in the current generation.
    assert not (await send(65535, 20)).deduplicated
    wrapped = await send(1, 21, 30)
    assert not wrapped.deduplicated
    async with seeded.sessionmaker() as db:
        row = await db.get(SensorReading, wrapped.reading_id)
        assert row is not None and row.seq_epoch == 6


async def login(client: AsyncClient) -> None:
    auth = await client.post(
        "/api/v1/auth/login", json={"username": "dr.lin", "password": "WeimeiDoctor#2026"}
    )
    client.headers["Authorization"] = "Bearer " + auth.json()["access_token"]


async def test_same_instant_across_transports_and_clinical_inputs(
    seeded: DatabaseManager, test_settings: Settings
) -> None:
    app = create_app(settings=test_settings, db=seeded)
    instant = now_mysql_naive().replace(microsecond=0) - timedelta(minutes=10)
    local = instant.replace(tzinfo=MYSQL_TZ)
    utc = local.astimezone(UTC)
    mqtt = MqttTelemetryAdapter(test_settings, app.state.telemetry_pipeline)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        for i, stamp in enumerate([utc.isoformat().replace("+00:00", "Z"), local.isoformat()]):
            wound = WoundCreateRequest.model_validate(
                dict(
                    wound_code="TZ",
                    wound_type="POST_OP_SSI",
                    wound_site="foot",
                    onset_date=stamp,
                    next_dressing_due_at=stamp,
                )
            )
            assert wound.onset_date == wound.next_dressing_due_at == instant
            for body in [
                dict(
                    payload_format="hex20",
                    raw_hex=hex_frame(400),
                    boot_epoch=10 + i,
                    captured_at=stamp,
                    received_at=stamp,
                ),
                dict(raw_json=dict(PHYSICAL, seq_no=401, captured_at=stamp, boot_epoch=10 + i)),
            ]:
                res = await client.post(INGEST, json=dict(device_uid=UID, **body))
                assert res.status_code == 200, res.text
                assert not res.json()["deduplicated"]
                assert res.json()["reading"]["recorded_at"] == instant.isoformat()
                async with seeded.sessionmaker() as db:
                    row = await db.get(SensorReading, res.json()["reading_id"])
                    assert row is not None and row.seq_epoch == 10 + i
                    ms = await db.get(MonitoringSession, row.session_id)
                    assert ms is not None
                    wid = ms.wound_id
            async with seeded.sessionmaker() as db:
                result = await mqtt.handle_message(
                    db,
                    topic="devices/" + UID,
                    payload=json.dumps(dict(PHYSICAL, seq_no=410 + i, captured_at=stamp)).encode(),
                )
                assert result.reading and result.reading.recorded_at == instant
            for route, key, fields in [
                ("measurements", "measured_at", dict(area_cm2=3)),
                ("care-events", "occurred_at", dict(event_type="MEDICATION", title="用药")),
            ]:
                response = await client.post(
                    f"/api/v1/wounds/{wid}/{route}", json={**fields, key: stamp}
                )
                assert response.status_code == 201, response.text
                assert response.json()[key] == instant.isoformat()


async def test_future_guard_and_windows(
    seeded: DatabaseManager, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings=test_settings, db=seeded)
    future = now_mysql_naive() + timedelta(minutes=10)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        payload = dict(device_uid=UID, raw_json=dict(PHYSICAL, seq_no=1222))
        for fields in [
            dict(captured_at=future.isoformat()),
            dict(received_at=future.isoformat()),
            dict(captured_at=future.isoformat(), received_at=future.isoformat()),
        ]:
            res = await client.post(INGEST, json={**payload, **fields})
            assert res.status_code == 409, res.text
        live = await client.post(INGEST, json=payload)
        assert live.status_code == 200 and not live.json()["deduplicated"]
        sid = live.json()["session_id"]
        async with seeded.sessionmaker() as db:
            ms = await db.get(MonitoringSession, sid)
            assert ms is not None
            wid = ms.wound_id
            wound = await db.get(Wound, wid)
            assert wound is not None
            wound.next_dressing_due_at = future
            await db.commit()
            # Compare the same server clock instant, including the live patch countdown.
            as_of = now_mysql_naive()
            monkeypatch.setattr("app.services.clinical_service.now_mysql_naive", lambda: as_of)
            before = await _build_wound_summary(db, wound)
            trend = await analyze_wound_trends(db, wound_id=wid)
            healing = await analyze_wound_healing(db, wound_id=wid)
            stage = await resolve_wound_current_stage(db, wound)
            assert trend.recent_24h_valid_count == 1
            assert before.latest_valid_reading and before.latest_kinetics
            assert before.next_dressing_due_at == future
            url = f"/api/v1/wounds/{wid}/readings?hours=24"
            history = await client.get(url)
            assert history.status_code == 200 and history.json()
            reading = SensorReading(
                session_id=sid,
                seq_no=1223,
                recorded_at=future,
                data_source="HARDWARE_WIFI",
                humidity_pct=60,
                **PHYSICAL,
            )
            db.add(reading)
            await db.flush()
            db.add_all(
                [
                    WoundMeasurement(
                        wound_id=wid, measured_at=future, area_cm2=499, stage_label="INFECTION"
                    ),
                    CareEvent(
                        wound_id=wid, occurred_at=future, title="未来护理", event_type="MEDICATION"
                    ),
                    KineticsAssessment(
                        session_id=sid,
                        reading_id=reading.id,
                        assessed_at=future,
                        lacs_release_rate_pct=99,
                        zfms_pod_activity=99,
                        zfms_sod_activity=1,
                        wound_stage="INFECTION",
                        risk_score=99,
                    ),
                ]
            )
            await db.commit()
            assert await _build_wound_summary(db, wound) == before
            assert await analyze_wound_trends(db, wound_id=wid) == trend
            assert await analyze_wound_healing(db, wound_id=wid) == healing
            assert await resolve_wound_current_stage(db, wound) == stage
            assert (await client.get(url)).json() == history.json()


def test_upgrade_and_guarded_downgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "generations.db"
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_PATH", str(path))
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    old = "0003_nullable_report_risk_score"
    new = "0004_sensor_reading_seq_epoch"
    try:
        command.upgrade(cfg, old)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("""INSERT INTO t_sensor_reading VALUES
            (1,1,42,'2026-01-01 10:00:00',7,10,5,36,60,6,0,0,0,1000,'AA55',
            'HARDWARE_WIFI','cal-mxene-v1.0','VALID','{}','[]')""")
        command.upgrade(cfg, new)
        with closing(sqlite3.connect(path)) as conn, conn:
            assert conn.execute(
                "SELECT seq_epoch,seq_no,raw_hex_frame FROM t_sensor_reading"
            ).fetchall() == [(0, 42, "AA55")]
            indexes = {r[1] for r in conn.execute("PRAGMA index_list(t_sensor_reading)")}
            assert {"idx_reading_session_time", "idx_reading_quality_source"} <= indexes
            unique_keys = [
                [col[2] for col in conn.execute("SELECT * FROM pragma_index_info(?)", (idx[1],))]
                for idx in conn.execute("PRAGMA index_list(t_sensor_reading)")
                if idx[2]
            ]
            assert unique_keys == [["session_id", "seq_epoch", "seq_no"]]
            conn.execute("UPDATE t_sensor_reading SET seq_epoch=1")
        with pytest.raises(RuntimeError, match="seq_epoch"):
            command.downgrade(cfg, old)
        with closing(sqlite3.connect(path)) as conn, conn:
            assert conn.execute("SELECT seq_epoch FROM t_sensor_reading").fetchone() == (1,)
            conn.execute("UPDATE t_sensor_reading SET seq_epoch=0")
        command.downgrade(cfg, old)
        with closing(sqlite3.connect(path)) as conn:
            assert "seq_epoch" not in {
                r[1] for r in conn.execute("PRAGMA table_info(t_sensor_reading)")
            }
            assert conn.execute("SELECT seq_no FROM t_sensor_reading").fetchone() == (42,)
    finally:
        get_settings.cache_clear()
