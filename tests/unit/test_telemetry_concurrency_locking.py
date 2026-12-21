"""Offline concurrency & MySQL 8.4 lock-order tests for P1-03.

Verification scope distinction:
- **SQLite (`aiosqlite` in-memory / real SQLAlchemy ORM)** verifies:
  independent-`AsyncSession` multi-coroutine concurrency, single-process per-`session_id`
  `asyncio.Lock` serialization, idempotent deduplication, partial rollback recovery,
  non-blocking cross-session parallelism, interleaved patch-swap vs in-flight telemetry,
  and `asyncio.CancelledError` lock cleanup.
- **MySQL 8.4 dialect SQL / runtime-interception verification** verifies:
  under `dialect.name == "mysql"`, `pipeline.ingest`, `create_wound_measurement`, and
  `create_monitoring_session` emit real `SELECT ... FOR UPDATE` clauses in the exact
  deadlock-free table order `t_wound -> t_device -> t_monitoring_session`.
"""

import asyncio
import contextlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import mysql as mysql_dialect
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.models import (
    Base,
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patch,
    SensorReading,
    Wound,
)
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest, WoundMeasurementCreateRequest
from app.schemas.common import DataSource
from app.services.clinical_service import create_monitoring_session, create_wound_measurement
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry import pipeline as pipeline_module
from app.services.telemetry.consumers.analytics import (
    KINETICS_MODEL_VERSION,
    integrate_cumulative_lacs_release,
)
from app.services.telemetry.normalizer import DeviceKalmanBank
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope

_DOCTOR = TokenPayload(
    user_id=1,
    username="dr.lin",
    full_name="林舒言 副主任医师",
    role=UserRole.DOCTOR,
    linked_patient_id=None,
)


def _make_hex_envelope(
    *,
    device_uid: str,
    seq_no: int,
    captured_at: Any,
    ph: float = 6.80,
    ros: float = 35.0,
    glucose: float = 5.6,
    temp: float = 36.6,
    conductivity: float = 5.8,
    battery_pct: int = 88,
    battery_mv: int = 4020,
    session_id: int | None = None,
) -> RawTelemetryEnvelope:
    raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
        ph_value=ph,
        ros_umol=ros,
        glucose_mmol=glucose,
        conductivity_ms=conductivity,
    )
    raw_hex = encode_hex20_frame(
        seq_no=seq_no,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glu,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=temp,
        battery_pct=battery_pct,
        battery_mv=battery_mv,
    )
    return RawTelemetryEnvelope(
        device_uid=device_uid,
        data_source=DataSource.HARDWARE_WIFI,
        payload_format="hex20",
        raw_hex=raw_hex,
        session_id=session_id,
        captured_at=captured_at,
        received_at=captured_at,
    )


async def _open_fresh_session(
    db_manager: DatabaseManager,
    *,
    wound_idx: int = 0,
    patch_sn: str = "WM-P103-SPARE-001",
) -> tuple[int, int, str, int, Any]:
    """Swap to a fresh ACTIVE session and return (sid, wid, device_uid, device_id, started_at)."""
    async with db_manager.sessionmaker() as session:
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        wound = wounds[wound_idx]
        active = await session.scalar(
            select(MonitoringSession).where(
                MonitoringSession.wound_id == wound.id,
                MonitoringSession.status == "ACTIVE",
            )
        )
        assert active is not None
        device = await session.scalar(select(Device).where(Device.id == active.device_id))
        assert device is not None
        spare = Patch(
            patch_sn=patch_sn,
            batch_no="B2026-P103",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare)
        await session.commit()

        resp = await create_monitoring_session(
            session,
            _DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=spare.id,
                end_reason="PATCH_CHANGE",
            ),
        )
        return resp.id, wound.id, device.device_uid, device.id, resp.started_at


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_concurrent_distinct_seq_no_zero_lost_lacs_increment(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 1 (SQLite): Concurrent distinct seq_no frames lose zero LACS increments."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    sid, _wid, device_uid, _did, started_at = await _open_fresh_session(
        db_manager, wound_idx=3, patch_sn="WM-P103-S1"
    )
    pipeline = TelemetryPipeline()

    # Mix increasing & out-of-order timestamps across 6 distinct seq_no frames
    frame_specs = [
        (101, 1, 6.75, 30.0, 5.5),
        (102, 3, 7.60, 180.0, 11.2),
        (103, 2, 7.20, 95.0, 8.4),
        (104, 5, 8.10, 320.0, 15.5),
        (105, 4, 7.80, 240.0, 13.0),
        (106, 6, 6.95, 65.0, 6.5),
    ]

    async def _ingest_one(spec: tuple[int, int, float, float, float]) -> Any:
        seq_no, hour_off, ph, ros, glu = spec
        env = _make_hex_envelope(
            device_uid=device_uid,
            seq_no=seq_no,
            captured_at=started_at + timedelta(hours=hour_off),
            ph=ph,
            ros=ros,
            glucose=glu,
            session_id=sid,
        )
        async with db_manager.sessionmaker() as session:
            return await pipeline.ingest(session, env)

    results = await asyncio.gather(*[_ingest_one(sp) for sp in frame_specs])
    assert all(r.accepted and not r.deduplicated for r in results)
    assert pipeline._session_locks == {}

    async with db_manager.sessionmaker() as session:
        reading_count = int(
            (
                await session.scalar(
                    select(func.count(SensorReading.id)).where(SensorReading.session_id == sid)
                )
            )
            or 0
        )
        kin_rows = (
            await session.execute(
                select(
                    KineticsAssessment.assessed_at,
                    KineticsAssessment.id,
                    KineticsAssessment.lacs_release_rate_pct,
                )
                .where(
                    KineticsAssessment.session_id == sid,
                    KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
                )
                .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
            )
        ).all()
        ms = await session.scalar(select(MonitoringSession).where(MonitoringSession.id == sid))
        assert ms is not None
        assert reading_count == 6
        assert len(kin_rows) == 6
        expected = integrate_cumulative_lacs_release(
            [(r[0], int(r[1]), float(r[2])) for r in kin_rows],
            session_started_at=started_at,
        )
        assert ms.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
        assert ms.cumulative_lacs_release_pct > 5.0


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_concurrent_duplicate_seq_no_single_commit_and_kalman(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 2 (SQLite): Concurrent identical (session_id, seq_no) updates DB & Kalman once."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    sid, _wid, device_uid, _did, started_at = await _open_fresh_session(
        db_manager, wound_idx=3, patch_sn="WM-P103-S2"
    )
    pipeline = TelemetryPipeline()

    # Prime baseline reading (ROS=30.0) at +1h
    base_env = _make_hex_envelope(
        device_uid=device_uid,
        seq_no=200,
        captured_at=started_at + timedelta(hours=1),
        ros=30.0,
        session_id=sid,
    )
    async with db_manager.sessionmaker() as session:
        base_res = await pipeline.ingest(session, base_env)
        assert base_res.accepted and not base_res.deduplicated

    ref_bank = DeviceKalmanBank()
    ref_bank.filter_value(sid, "ros", 30.0)
    expected_ros_once = round(ref_bank.filter_value(sid, "ros", 220.0), 1)
    expected_ros_twice = round(ref_bank.filter_value(sid, "ros", 220.0), 1)
    assert expected_ros_once != expected_ros_twice

    # 5 concurrent identical frames (independent AsyncSession per coroutine)
    async def _ingest_dup() -> Any:
        env = _make_hex_envelope(
            device_uid=device_uid,
            seq_no=201,
            captured_at=started_at + timedelta(hours=2),
            ros=220.0,
            session_id=sid,
        )
        async with db_manager.sessionmaker() as session:
            return await pipeline.ingest(session, env)

    resps = await asyncio.gather(*[_ingest_dup() for _ in range(5)])
    assert [r.deduplicated for r in resps].count(False) == 1
    assert [r.deduplicated for r in resps].count(True) == 4
    assert pipeline._session_locks == {}

    actual_ros = round(pipeline.normalizer.kalman_bank.snapshot_session(sid)["ros"], 1)
    assert actual_ros == expected_ros_once

    async with db_manager.sessionmaker() as session:
        cnt_r = int(
            (
                await session.scalar(
                    select(func.count(SensorReading.id)).where(SensorReading.session_id == sid)
                )
            )
            or 0
        )
        cnt_k = int(
            (
                await session.scalar(
                    select(func.count(KineticsAssessment.id)).where(
                        KineticsAssessment.session_id == sid
                    )
                )
            )
            or 0
        )
        assert cnt_r == 2
        assert cnt_k == 2


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_parallel_different_sessions_non_blocking_and_isolated(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 3 (SQLite): Different devices/sessions execute in parallel without global lock."""
    db_file = tmp_path / "p1_03_parallel.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 10},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    file_db = DatabaseManager(settings=test_settings, engine=engine)
    try:
        await seed_demo_data_if_empty(file_db, test_settings)
        sid_a, _wa, uid_a, _da, t_a = await _open_fresh_session(
            file_db, wound_idx=0, patch_sn="WM-P103-S3A"
        )
        sid_b, _wb, uid_b, _db, t_b = await _open_fresh_session(
            file_db, wound_idx=1, patch_sn="WM-P103-S3B"
        )
        pipeline = TelemetryPipeline()

        # Barrier inside normalize_with_candidate proves BOTH sessions enter their per-session
        # critical sections simultaneously without being serialized by any global lock.
        orig_norm = pipeline.normalizer.normalize_with_candidate
        entered: set[int] = set()
        both_entered = asyncio.Event()

        def _spy_norm(*args: Any, **kwargs: Any) -> Any:
            entered.add(int(kwargs["session_id"]))
            if {sid_a, sid_b}.issubset(entered):
                both_entered.set()
            return orig_norm(*args, **kwargs)

        monkeypatch.setattr(pipeline.normalizer, "normalize_with_candidate", _spy_norm)

        orig_persist = pipeline_module.persist_reading

        async def _barrier_persist(
            session: AsyncSession,
            normalized: Any,
            device: Device,
            frame: Any,
            *,
            update_device_state: bool = True,
        ) -> SensorReading:
            await asyncio.wait_for(both_entered.wait(), timeout=2.0)
            return await orig_persist(
                session, normalized, device, frame, update_device_state=update_device_state
            )

        monkeypatch.setattr(pipeline_module, "persist_reading", _barrier_persist)

        async def _run(uid: str, sid: int, ts: Any, ph: float, ros: float) -> Any:
            env = _make_hex_envelope(
                device_uid=uid,
                seq_no=301,
                captured_at=ts + timedelta(hours=1),
                ph=ph,
                ros=ros,
                session_id=sid,
            )
            async with file_db.sessionmaker() as session:
                return await pipeline.ingest(session, env)

        res_a, res_b = await asyncio.gather(
            _run(uid_a, sid_a, t_a, 8.40, 420.0),
            _run(uid_b, sid_b, t_b, 6.65, 28.0),
        )
        assert both_entered.is_set()
        assert res_a.session_id == sid_a and res_b.session_id == sid_b
        assert pipeline.normalizer.kalman_bank.snapshot_session(sid_a)["ph"] == pytest.approx(
            8.40, abs=0.05
        )
        assert pipeline.normalizer.kalman_bank.snapshot_session(sid_b)["ph"] == pytest.approx(
            6.65, abs=0.05
        )
        assert pipeline._session_locks == {}
    finally:
        await file_db.close()


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_concurrent_partial_rollback_preserves_valid_transactions(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 4 (SQLite): Failing concurrent frames roll back without poisoning sibling frames."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    sid, _wid, device_uid, _did, started_at = await _open_fresh_session(
        db_manager, wound_idx=2, patch_sn="WM-P103-S4"
    )
    pipeline = TelemetryPipeline()

    # Baseline frame (seq=400, ROS=30.0)
    async with db_manager.sessionmaker() as session:
        await pipeline.ingest(
            session,
            _make_hex_envelope(
                device_uid=device_uid,
                seq_no=400,
                captured_at=started_at + timedelta(minutes=30),
                ros=30.0,
                session_id=sid,
            ),
        )

    orig_persist = pipeline_module.persist_reading
    orig_kinetics = pipeline_module.run_kinetics_assessment

    async def _flaky_persist(
        session: AsyncSession,
        normalized: Any,
        device: Device,
        frame: Any,
        *,
        update_device_state: bool = True,
    ) -> SensorReading:
        if frame.seq_no == 402:
            raise RuntimeError("injected persist failure on seq 402")
        return await orig_persist(
            session, normalized, device, frame, update_device_state=update_device_state
        )

    async def _flaky_kinetics(
        session: AsyncSession,
        reading: SensorReading,
        monitoring_session: MonitoringSession,
        wound: Wound,
        *,
        update_wound_stage: bool = True,
    ) -> KineticsAssessment | None:
        if reading.seq_no == 403:
            raise RuntimeError("injected kinetics failure on seq 403")
        return await orig_kinetics(
            session,
            reading,
            monitoring_session,
            wound,
            update_wound_stage=update_wound_stage,
        )

    monkeypatch.setattr(pipeline_module, "persist_reading", _flaky_persist)
    monkeypatch.setattr(pipeline_module, "run_kinetics_assessment", _flaky_kinetics)

    async def _send(seq_no: int, hours: int, ros: float) -> Any:
        env = _make_hex_envelope(
            device_uid=device_uid,
            seq_no=seq_no,
            captured_at=started_at + timedelta(hours=hours),
            ros=ros,
            session_id=sid,
        )
        async with db_manager.sessionmaker() as session:
            return await pipeline.ingest(session, env)

    outcomes = await asyncio.gather(
        _send(401, 1, 35.0),
        _send(402, 2, 1000.0),  # fails in persist
        _send(403, 2, 950.0),  # fails in kinetics
        _send(404, 2, 40.0),
        return_exceptions=True,
    )
    assert not isinstance(outcomes[0], BaseException)
    assert isinstance(outcomes[1], RuntimeError)
    assert isinstance(outcomes[2], RuntimeError)
    assert not isinstance(outcomes[3], BaseException)
    assert pipeline._session_locks == {}

    # Kalman ROS must remain clean (< 45.0, zero contamination from 1000.0 / 950.0 rollbacks)
    assert pipeline.normalizer.kalman_bank.snapshot_session(sid)["ros"] < 45.0

    async with db_manager.sessionmaker() as session:
        seqs = list(
            (
                await session.scalars(
                    select(SensorReading.seq_no)
                    .where(SensorReading.session_id == sid)
                    .order_by(SensorReading.seq_no.asc())
                )
            ).all()
        )
        assert seqs == [400, 401, 404]
        kin_rows = (
            await session.execute(
                select(
                    KineticsAssessment.assessed_at,
                    KineticsAssessment.id,
                    KineticsAssessment.lacs_release_rate_pct,
                )
                .where(
                    KineticsAssessment.session_id == sid,
                    KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
                )
                .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
            )
        ).all()
        ms = await session.scalar(select(MonitoringSession).where(MonitoringSession.id == sid))
        assert ms is not None
        expected = integrate_cumulative_lacs_release(
            [(r[0], int(r[1]), float(r[2])) for r in kin_rows],
            session_started_at=started_at,
        )
        assert ms.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_interleaved_patch_swap_and_inflight_telemetry(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 5 (SQLite): In-flight telemetry on closed S1 falls back to isolated backfill."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    s1_id, wound_id, device_uid, device_id, s1_start = await _open_fresh_session(
        db_manager, wound_idx=2, patch_sn="WM-P103-S5A"
    )
    async with db_manager.sessionmaker() as session:
        spare2 = Patch(
            patch_sn="WM-P103-S5B",
            batch_no="B2026-P103",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare2)
        await session.commit()
        spare2_id = spare2.id

    pipeline = TelemetryPipeline()

    # Pause S1 telemetry RIGHT AFTER validate_and_deduplicate while patch swap closes S1 -> S2
    orig_validate = pipeline_module.validate_and_deduplicate
    s1_validated = asyncio.Event()
    allow_s1_continue = asyncio.Event()

    async def _gated_validate(
        session: AsyncSession,
        frame: Any,
        *,
        received_at: Any = None,
        source_stream: str = "CLINICAL",
    ) -> Any:
        res = await orig_validate(
            session, frame, received_at=received_at, source_stream=source_stream
        )
        if frame.seq_no == 501:
            s1_validated.set()
            await allow_s1_continue.wait()
        return res

    monkeypatch.setattr(pipeline_module, "validate_and_deduplicate", _gated_validate)

    t_s1 = s1_start + timedelta(minutes=2)
    t_s2 = now_mysql_naive().replace(microsecond=0) + timedelta(minutes=20)

    async def _inflight_s1_ingest() -> Any:
        env = _make_hex_envelope(
            device_uid=device_uid,
            seq_no=501,
            captured_at=t_s1,
            ph=8.40,
            ros=460.0,
            glucose=18.5,
            temp=38.8,
            conductivity=16.0,
            battery_pct=18,
            battery_mv=3460,
        )
        async with db_manager.sessionmaker() as session:
            return await pipeline.ingest(session, env)

    s1_task = asyncio.create_task(_inflight_s1_ingest())
    await asyncio.wait_for(s1_validated.wait(), timeout=2.0)

    # Swap patch on an independent session -> closes S1 and opens S2 (starts from 0.0)
    async with db_manager.sessionmaker() as session:
        s2_resp = await create_monitoring_session(
            session,
            _DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=wound_id,
                device_id=device_id,
                patch_id=spare2_id,
                end_reason="PATCH_CHANGE",
            ),
        )
        s2_id = s2_resp.id
        assert s2_resp.cumulative_lacs_release_pct == 0.0
    pipeline.reset_closed_sessions([s1_id])

    # Send a healthy live frame on S2 establishing S2's device snapshot, stage, and Kalman state
    async with db_manager.sessionmaker() as session:
        s2_live = await pipeline.ingest(
            session,
            _make_hex_envelope(
                device_uid=device_uid,
                seq_no=502,
                captured_at=t_s2,
                ph=6.72,
                ros=28.0,
                glucose=5.4,
                temp=36.4,
                conductivity=5.6,
                battery_pct=94,
                battery_mv=4110,
                session_id=s2_id,
            ),
        )
        assert s2_live.session_id == s2_id

    async with db_manager.sessionmaker() as session:
        s2_before = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == s2_id)
        )
        w_before = await session.scalar(select(Wound).where(Wound.id == wound_id))
        assert s2_before is not None and w_before is not None
        s2_cum_before = s2_before.cumulative_lacs_release_pct
        wound_stage_before = w_before.current_stage
    s2_kalman_before = dict(pipeline.normalizer.kalman_bank.snapshot_session(s2_id))

    # Release in-flight S1 coroutine -> must observe S1.status == 'CLOSED' and isolate as backfill
    allow_s1_continue.set()
    s1_res = await s1_task
    assert s1_res.session_id == s1_id
    assert s1_res.alerts_triggered == 0

    async with db_manager.sessionmaker() as session:
        dev_after = await session.scalar(select(Device).where(Device.id == device_id))
        w_after = await session.scalar(select(Wound).where(Wound.id == wound_id))
        s2_after = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == s2_id)
        )
        assert dev_after is not None and w_after is not None and s2_after is not None
        assert dev_after.battery_pct == 94
        assert dev_after.last_seen_at == t_s2
        assert w_after.current_stage == wound_stage_before
        assert s2_after.cumulative_lacs_release_pct == s2_cum_before

    assert pipeline.normalizer.kalman_bank.snapshot_session(s2_id) == s2_kalman_before
    assert pipeline._session_locks == {}


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_cancelled_error_cleans_locks_and_allows_subsequent_ingest(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 6 (SQLite): CancelledError rolls back DB, discards candidates & clears locks."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    sid, _wid, device_uid, _did, started_at = await _open_fresh_session(
        db_manager, wound_idx=1, patch_sn="WM-P103-S6"
    )
    pipeline = TelemetryPipeline()

    orig_persist = pipeline_module.persist_reading
    in_persist = asyncio.Event()
    never_set = asyncio.Event()

    async def _hanging_persist(
        session: AsyncSession,
        normalized: Any,
        device: Device,
        frame: Any,
        *,
        update_device_state: bool = True,
    ) -> SensorReading:
        if frame.seq_no == 601:
            in_persist.set()
            await never_set.wait()
        return await orig_persist(
            session, normalized, device, frame, update_device_state=update_device_state
        )

    monkeypatch.setattr(pipeline_module, "persist_reading", _hanging_persist)

    async def _run_cancel_target() -> Any:
        env = _make_hex_envelope(
            device_uid=device_uid,
            seq_no=601,
            captured_at=started_at + timedelta(hours=1),
            ros=999.0,
            session_id=sid,
        )
        async with db_manager.sessionmaker() as session:
            return await pipeline.ingest(session, env)

    task = asyncio.create_task(_run_cancel_target())
    await asyncio.wait_for(in_persist.wait(), timeout=2.0)
    assert sid in pipeline._session_locks

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()

    # Session lock dict MUST be clean and Kalman candidates discarded
    assert pipeline._session_locks == {}
    assert pipeline.normalizer.kalman_bank.snapshot_session(sid) == {}

    # Subsequent valid frame on the same session proceeds immediately without blocking
    async with db_manager.sessionmaker() as session:
        res_ok = await asyncio.wait_for(
            pipeline.ingest(
                session,
                _make_hex_envelope(
                    device_uid=device_uid,
                    seq_no=602,
                    captured_at=started_at + timedelta(hours=2),
                    ros=32.0,
                    session_id=sid,
                ),
            ),
            timeout=2.0,
        )
    assert res_ok.accepted and res_ok.reading is not None
    assert res_ok.reading.ros_umol == 32.0
    assert pipeline._session_locks == {}


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_03_mysql_dialect_for_update_and_lock_order(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 7 (MySQL 8.4 dialect SQL check): Verify FOR UPDATE and strict lock table order."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    sid, wound_id, device_uid, device_id, started_at = await _open_fresh_session(
        db_manager, wound_idx=0, patch_sn="WM-P103-S7A"
    )
    async with db_manager.sessionmaker() as session:
        spare_b = Patch(
            patch_sn="WM-P103-S7B",
            batch_no="B2026-P103",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare_b)
        await session.commit()
        spare_b_id = spare_b.id

    mysql_d = mysql_dialect.dialect()

    class _FakeMySqlBind:
        dialect = mysql_d

    def _attach_mysql_sql_spy(session: AsyncSession) -> list[str]:
        captured: list[str] = []
        orig_scalar = session.scalar
        orig_scalars = session.scalars

        monkeypatch.setattr(session, "get_bind", lambda *_a, **_kw: _FakeMySqlBind())

        async def _spy_scalar(statement: Any, *args: Any, **kwargs: Any) -> Any:
            if hasattr(statement, "compile"):
                captured.append(str(statement.compile(dialect=mysql_d)))
            return await orig_scalar(statement, *args, **kwargs)

        async def _spy_scalars(statement: Any, *args: Any, **kwargs: Any) -> Any:
            if hasattr(statement, "compile"):
                captured.append(str(statement.compile(dialect=mysql_d)))
            return await orig_scalars(statement, *args, **kwargs)

        monkeypatch.setattr(session, "scalar", _spy_scalar)
        monkeypatch.setattr(session, "scalars", _spy_scalars)
        return captured

    # 1. Verify TelemetryPipeline.ingest emits FOR UPDATE in order:
    #    t_wound -> t_device -> t_monitoring_session (BEFORE in-lock sensor_reading queries)
    pipeline = TelemetryPipeline()
    async with db_manager.sessionmaker() as session:
        sql_ingest = _attach_mysql_sql_spy(session)
        await pipeline.ingest(
            session,
            _make_hex_envelope(
                device_uid=device_uid,
                seq_no=701,
                captured_at=started_at + timedelta(hours=1),
                session_id=sid,
            ),
        )

    for_update_ingest = [(idx, sql) for idx, sql in enumerate(sql_ingest) if "FOR UPDATE" in sql]
    assert len(for_update_ingest) == 3, sql_ingest
    assert "FROM t_wound" in for_update_ingest[0][1]
    assert "FROM t_device" in for_update_ingest[1][1]
    assert "FROM t_monitoring_session" in for_update_ingest[2][1]

    last_lock_idx = for_update_ingest[2][0]
    in_lock_reading_queries = [
        idx
        for idx, sql in enumerate(sql_ingest)
        if idx > last_lock_idx and "FROM t_sensor_reading" in sql
    ]
    assert len(in_lock_reading_queries) >= 2  # dedup + max(recorded_at) strictly AFTER FOR UPDATE

    # 2. Verify create_wound_measurement emits FOR UPDATE on t_wound first
    async with db_manager.sessionmaker() as session:
        wound_obj = await session.scalar(select(Wound).where(Wound.id == wound_id))
        assert wound_obj is not None
        sql_meas = _attach_mysql_sql_spy(session)
        await create_wound_measurement(
            session,
            wound_obj,
            _DOCTOR,
            WoundMeasurementCreateRequest(
                measured_at=started_at + timedelta(hours=2),
                area_cm2=5.2,
                depth_mm=1.8,
                exudate_level="LOW",
                granulation_pct=65.0,
                stage_label="PROLIFERATION",
            ),
        )

    for_update_meas = [sql for sql in sql_meas if "FOR UPDATE" in sql]
    assert len(for_update_meas) == 1, sql_meas
    assert "FROM t_wound" in for_update_meas[0]
    assert sql_meas.index(for_update_meas[0]) == 0

    # 3. Verify create_monitoring_session shares the exact prefix lock order:
    #    t_wound -> t_device -> t_monitoring_session
    async with db_manager.sessionmaker() as session:
        sql_swap = _attach_mysql_sql_spy(session)
        await create_monitoring_session(
            session,
            _DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=wound_id,
                device_id=device_id,
                patch_id=spare_b_id,
                end_reason="PATCH_CHANGE",
            ),
        )

    for_update_swap = [sql for sql in sql_swap if "FOR UPDATE" in sql]
    assert len(for_update_swap) >= 3, sql_swap
    assert "FROM t_wound" in for_update_swap[0]
    assert "FROM t_device" in for_update_swap[1]
    assert "FROM t_monitoring_session" in for_update_swap[2]
