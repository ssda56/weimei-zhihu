"""Phase 16 P1-05: O(1) incremental LACS integral and deterministic recalibration."""

from datetime import timedelta

import pytest
from sqlalchemy import event, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import KineticsAssessment, MonitoringSession, Patch, SensorReading
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest
from app.schemas.common import DataSource
from app.services.clinical_service import create_monitoring_session
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.consumers import analytics as analytics_module
from app.services.telemetry.consumers.analytics import (
    KINETICS_MODEL_VERSION,
    integrate_cumulative_lacs_release,
)
from app.services.telemetry.pipeline import TelemetryPipeline
from tests.unit.phase16_helpers import (
    DOCTOR,
    create_clean_clinical_wound,
    ingest_once,
    make_envelope,
)

HIGH = dict(ph=8.5, ros=480.0, glucose=22.5, temp=38.8, conductivity=16.0)
NORMAL = dict(ph=6.75, ros=30.0, glucose=5.5, temp=36.5, conductivity=5.8)


async def _point_values(
    db_manager: DatabaseManager, session_id: int, source_stream: str | None = None
) -> list[tuple]:
    stmt = (
        select(
            KineticsAssessment.assessed_at,
            KineticsAssessment.id,
            KineticsAssessment.lacs_release_rate_pct,
        )
        .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
        .where(
            KineticsAssessment.session_id == session_id,
            KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
        )
        .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
    )
    if source_stream is not None:
        stmt = stmt.where(SensorReading.source_stream == source_stream)
    async with db_manager.sessionmaker() as session:
        rows = (await session.execute(stmt)).all()
    return [(row[0], int(row[1]), float(row[2])) for row in rows]


async def _lacs_cursor(
    db_manager: DatabaseManager, session_id: int
) -> tuple[str, object, object, object]:
    async with db_manager.sessionmaker() as session:
        ms = await session.get(MonitoringSession, session_id)
        assert ms is not None
        return (
            ms.lacs_integral_source_mode,
            ms.lacs_last_assessed_at,
            ms.lacs_last_assessment_id,
            ms.lacs_last_release_rate_pct,
        )


async def test_p1_05_200plus_sequential_frames_match_full_integration_without_full_scan(
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=120)
    ctx = await create_clean_clinical_wound(db_manager, suffix="SEQ210", started_at=started)
    pipeline = TelemetryPipeline()

    real_integrate = analytics_module.integrate_cumulative_lacs_release
    integration_calls: list[int] = []

    def _counting_integrate(points: object, **kwargs: object) -> float:
        integration_calls.append(1)
        return real_integrate(points, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(analytics_module, "integrate_cumulative_lacs_release", _counting_integrate)

    full_history_scans: list[str] = []

    def _capture_sql(conn: object, cursor: object, statement: str, *args: object) -> None:
        lowered = statement.lower()
        if "join t_sensor_reading" in lowered and "limit" not in lowered:
            full_history_scans.append(statement)

    sync_engine = db_manager.engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _capture_sql)
    try:
        # 4 simulator frames establish a separate accumulation context before the switch.
        for idx, hours in enumerate((0.25, 0.5, 0.75, 1.0), start=1):
            response = await ingest_once(
                db_manager,
                pipeline,
                make_envelope(
                    device_uid=ctx.device_uid,
                    session_id=ctx.session_id,
                    data_source=DataSource.SIMULATOR,
                    seq_no=idx,
                    captured_at=started + timedelta(hours=hours),
                    **HIGH,
                ),
            )
            assert response.accepted and not response.deduplicated

        async with db_manager.sessionmaker() as session:
            ms_after_sim = await session.get(MonitoringSession, ctx.session_id)
            assert ms_after_sim is not None
            assert ms_after_sim.cumulative_lacs_release_pct > 0.0
            assert ms_after_sim.lacs_integral_source_mode == "SIMULATOR"

        clinical_clock = started + timedelta(hours=2)
        for i in range(210):
            if i > 0:
                if i == 6:
                    clinical_clock += timedelta(hours=5)  # gap > 4h: contribution must be 0
                elif i in (8, 150):
                    clinical_clock += timedelta(hours=4)  # boundary exactly 4h: still allowed
                elif i == 100:
                    clinical_clock += timedelta(hours=5)
                elif i < 20:
                    clinical_clock += timedelta(hours=2)
                else:
                    clinical_clock += timedelta(hours=0.25)
            use_high = i != 1 if i < 21 else i % 2 == 0
            response = await ingest_once(
                db_manager,
                pipeline,
                make_envelope(
                    device_uid=ctx.device_uid,
                    session_id=ctx.session_id,
                    data_source=DataSource.HARDWARE_WIFI,
                    seq_no=i + 1,
                    captured_at=clinical_clock,
                    **(HIGH if use_high else NORMAL),
                ),
            )
            assert response.accepted and not response.deduplicated
            if i == 0:
                assert response.kinetics is not None
                async with db_manager.sessionmaker() as session:
                    switched = await session.get(MonitoringSession, ctx.session_id)
                    assert switched is not None
                    assert switched.lacs_integral_source_mode == "CLINICAL"
                    assert switched.cumulative_lacs_release_pct == pytest.approx(
                        float(response.kinetics.lacs_release_rate_pct) * 2.0 / 24.0,
                        abs=1e-9,
                    )
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture_sql)

    assert integration_calls == []
    assert full_history_scans == []
    clinical_points = await _point_values(db_manager, ctx.session_id, "CLINICAL")
    assert len(clinical_points) == 210
    expected = real_integrate(clinical_points, session_started_at=started)
    async with db_manager.sessionmaker() as session:
        final = await session.get(MonitoringSession, ctx.session_id)
        assert final is not None
        assert final.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
        assert final.cumulative_lacs_release_pct == pytest.approx(100.0, abs=1e-9)
        assert final.lacs_integral_source_mode == "CLINICAL"
        assert final.lacs_last_assessed_at == clinical_points[-1][0]
        assert final.lacs_last_assessment_id == clinical_points[-1][1]
        assert final.lacs_last_release_rate_pct == clinical_points[-1][2]


async def test_p1_05_restart_resumes_from_persisted_cursor_without_recalibration(
    db_manager: DatabaseManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=3)
    ctx = await create_clean_clinical_wound(db_manager, suffix="RESTART", started_at=started)
    pipeline = TelemetryPipeline()
    original_integrate = analytics_module.integrate_cumulative_lacs_release
    calls: list[int] = []

    def _counting(points: object, **kwargs: object) -> float:
        calls.append(1)
        return original_integrate(points, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(analytics_module, "integrate_cumulative_lacs_release", _counting)

    for i in range(5):
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                seq_no=i + 1,
                captured_at=started + timedelta(minutes=15 * (i + 1)),
                **(HIGH if i % 2 == 0 else NORMAL),
            ),
        )
        assert response.accepted and not response.deduplicated
    before = await _lacs_cursor(db_manager, ctx.session_id)
    assert before[0] == "CLINICAL" and before[1] is not None

    restarted = TelemetryPipeline()
    assert restarted.normalizer.kalman_bank.snapshot_session(ctx.session_id) == {}
    for i in range(5, 12):
        response = await ingest_once(
            db_manager,
            restarted,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                seq_no=i + 1,
                captured_at=started + timedelta(minutes=15 * (i + 1)),
                **(HIGH if i % 3 == 0 else NORMAL),
            ),
        )
        assert response.accepted and not response.deduplicated

    points = await _point_values(db_manager, ctx.session_id, "CLINICAL")
    assert len(points) == 12
    expected = original_integrate(points, session_started_at=started)
    async with db_manager.sessionmaker() as session:
        ms = await session.get(MonitoringSession, ctx.session_id)
        assert ms is not None
        assert ms.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
        assert 0.0 < ms.cumulative_lacs_release_pct < 100.0
        assert ms.lacs_last_assessment_id == points[-1][1]
    assert calls == []


async def test_p1_05_out_of_order_backfill_recalibrates_gap_and_normal_interval(
    db_manager: DatabaseManager,
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=12)
    ctx = await create_clean_clinical_wound(db_manager, suffix="OOO", started_at=started)
    pipeline = TelemetryPipeline()

    for seq_no, at_hour, values in (
        (1, 1, NORMAL),
        (2, 7, HIGH),  # 6h gap from 1h -> out of reach (>4h), contributes 0
    ):
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                seq_no=seq_no,
                captured_at=started + timedelta(hours=at_hour),
                **values,
            ),
        )
        assert response.accepted and not response.deduplicated

    points_before = await _point_values(db_manager, ctx.session_id, "CLINICAL")
    expected_before = integrate_cumulative_lacs_release(points_before, session_started_at=started)
    async with db_manager.sessionmaker() as session:
        ms_before = await session.get(MonitoringSession, ctx.session_id)
        assert ms_before is not None
        assert ms_before.cumulative_lacs_release_pct == pytest.approx(expected_before, abs=1e-9)
    assert expected_before == pytest.approx(26.5 / 24.0, abs=1e-9)

    # 1. Insert inside the >4h gap: both new sub-intervals become integrable.
    gap_middle = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            seq_no=3,
            captured_at=started + timedelta(hours=4),
            **HIGH,
        ),
    )
    assert gap_middle.accepted and not gap_middle.deduplicated
    points_gap = await _point_values(db_manager, ctx.session_id, "CLINICAL")
    expected_gap = integrate_cumulative_lacs_release(points_gap, session_started_at=started)
    async with db_manager.sessionmaker() as session:
        ms_gap = await session.get(MonitoringSession, ctx.session_id)
        assert ms_gap is not None
        assert ms_gap.cumulative_lacs_release_pct == pytest.approx(expected_gap, abs=1e-9)
        assert ms_gap.cumulative_lacs_release_pct > expected_before
        assert ms_gap.lacs_last_assessment_id == points_gap[-1][1]
        assert ms_gap.lacs_last_assessed_at == points_gap[-1][0]
        assert ms_gap.lacs_integral_source_mode == "CLINICAL"

    # 2. Insert inside a normal interval (between 1h and 4h).
    normal_middle = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            seq_no=4,
            captured_at=started + timedelta(hours=2),
            **NORMAL,
        ),
    )
    assert normal_middle.accepted and not normal_middle.deduplicated
    points_normal = await _point_values(db_manager, ctx.session_id, "CLINICAL")
    expected_normal = integrate_cumulative_lacs_release(points_normal, session_started_at=started)
    async with db_manager.sessionmaker() as session:
        ms_normal = await session.get(MonitoringSession, ctx.session_id)
        assert ms_normal is not None
        assert ms_normal.cumulative_lacs_release_pct == pytest.approx(expected_normal, abs=1e-9)
        assert ms_normal.cumulative_lacs_release_pct != pytest.approx(expected_gap, abs=1e-6)
        assert ms_normal.lacs_last_assessment_id == points_normal[-1][1]


async def test_p1_05_patch_swap_resets_new_session_cumulative_and_cursor(
    db_manager: DatabaseManager,
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=2)
    ctx = await create_clean_clinical_wound(db_manager, suffix="SWAP", started_at=started)
    pipeline = TelemetryPipeline()
    for i in range(5):
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                seq_no=i + 1,
                captured_at=started + timedelta(minutes=10 * (i + 1)),
                **HIGH,
            ),
        )
        assert response.accepted and not response.deduplicated
    async with db_manager.sessionmaker() as session:
        old_ms = await session.get(MonitoringSession, ctx.session_id)
        assert old_ms is not None
        old_cumulative = old_ms.cumulative_lacs_release_pct
        assert old_cumulative > 0.0
        spare = Patch(
            patch_sn="PATCH-PH16-SWAP-SPARE",
            batch_no="B2026-PH16",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare)
        await session.commit()
        spare_id = spare.id

    new_started = now - timedelta(minutes=30)
    async with db_manager.sessionmaker() as session:
        switched = await create_monitoring_session(
            session,
            DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=ctx.wound_id,
                device_id=ctx.device_id,
                patch_id=spare_id,
                end_reason="PATCH_CHANGE",
            ),
            now=new_started,
        )
        assert switched.id != ctx.session_id
        assert switched.cumulative_lacs_release_pct == 0.0

    async with db_manager.sessionmaker() as session:
        new_ms = await session.get(MonitoringSession, switched.id)
        old_ms = await session.get(MonitoringSession, ctx.session_id)
        assert new_ms is not None and old_ms is not None
        assert new_ms.lacs_integral_source_mode == ""
        assert new_ms.lacs_last_assessed_at is None
        assert new_ms.lacs_last_assessment_id is None
        assert new_ms.lacs_last_release_rate_pct is None
        assert old_ms.cumulative_lacs_release_pct == pytest.approx(old_cumulative, abs=1e-9)

    fresh = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=switched.id,
            seq_no=1,
            captured_at=new_started + timedelta(minutes=10),
            **HIGH,
        ),
    )
    assert fresh.accepted and not fresh.deduplicated
    new_points = await _point_values(db_manager, switched.id, "CLINICAL")
    expected_new = integrate_cumulative_lacs_release(new_points, session_started_at=new_started)
    async with db_manager.sessionmaker() as session:
        new_after = await session.get(MonitoringSession, switched.id)
        old_after = await session.get(MonitoringSession, ctx.session_id)
        assert new_after is not None and old_after is not None
        assert new_after.cumulative_lacs_release_pct == pytest.approx(expected_new, abs=1e-9)
        assert 0.0 < new_after.cumulative_lacs_release_pct < old_cumulative
        assert new_after.lacs_integral_source_mode == "CLINICAL"
        assert old_after.cumulative_lacs_release_pct == pytest.approx(old_cumulative, abs=1e-9)


async def test_p1_05_seed_service_populates_consistent_lacs_cursor(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        sessions = list((await session.scalars(select(MonitoringSession))).all())
        assert len(sessions) == 4
        for ms in sessions:
            assert ms.lacs_integral_source_mode == "SIMULATOR"
            points = await _point_values(db_manager, ms.id, "SIMULATOR")
            assert points
            expected = integrate_cumulative_lacs_release(points, session_started_at=ms.started_at)
            assert ms.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
            assert ms.lacs_last_assessed_at == points[-1][0]
            assert ms.lacs_last_assessment_id == points[-1][1]
            assert ms.lacs_last_release_rate_pct == points[-1][2]
