"""Phase 16 P0-03: simulator/clinical Kalman, sequence, ordering and state isolation."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import Alert, Device, KineticsAssessment, MonitoringSession, SensorReading, Wound
from app.models.base import now_mysql_naive
from app.schemas.common import DataSource
from app.services.ai.orchestrator import execute_verified_pipeline
from app.services.ai.trend_service import analyze_wound_trends
from app.services.telemetry import pipeline as pipeline_module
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


async def _clinical_points(db_manager: DatabaseManager, session_id: int) -> list[tuple]:
    async with db_manager.sessionmaker() as session:
        rows = (
            await session.execute(
                select(
                    KineticsAssessment.assessed_at,
                    KineticsAssessment.id,
                    KineticsAssessment.lacs_release_rate_pct,
                )
                .join(SensorReading, KineticsAssessment.reading_id == SensorReading.id)
                .where(
                    KineticsAssessment.session_id == session_id,
                    KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
                    SensorReading.source_stream == "CLINICAL",
                )
                .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
            )
        ).all()
    return [(row[0], int(row[1]), float(row[2])) for row in rows]


async def test_p0_03_simulator_ph_never_pulls_first_real_kalman_or_saved_value(
    db_manager: DatabaseManager,
) -> None:
    """Reproduces P0-03: SIM pH 8.10 first, then real pH 6.60 stays identical to control."""
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=3)
    test_ctx = await create_clean_clinical_wound(db_manager, suffix="ZERO-TEST", started_at=started)
    control_ctx = await create_clean_clinical_wound(
        db_manager, suffix="ZERO-CTRL", started_at=started
    )
    pipeline = TelemetryPipeline()

    sim_resp = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=test_ctx.device_uid,
            session_id=test_ctx.session_id,
            data_source=DataSource.SIMULATOR,
            seq_no=1,
            captured_at=started + timedelta(minutes=15),
            ph=8.10,
            ros=120.0,
            glucose=8.0,
            temp=37.0,
            conductivity=8.5,
        ),
    )
    assert sim_resp.accepted and not sim_resp.deduplicated

    real_ts = started + timedelta(minutes=30)
    test_real = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=test_ctx.device_uid,
            session_id=test_ctx.session_id,
            data_source=DataSource.HARDWARE_WIFI,
            seq_no=1,
            captured_at=real_ts,
            ph=6.60,
            ros=30.0,
            glucose=5.5,
            temp=36.5,
            conductivity=5.8,
        ),
    )
    control_real = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=control_ctx.device_uid,
            session_id=control_ctx.session_id,
            data_source=DataSource.HARDWARE_WIFI,
            seq_no=1,
            captured_at=real_ts,
            ph=6.60,
            ros=30.0,
            glucose=5.5,
            temp=36.5,
            conductivity=5.8,
        ),
    )
    assert test_real.accepted and not test_real.deduplicated
    assert control_real.accepted and not control_real.deduplicated

    async with db_manager.sessionmaker() as session:
        test_row = await session.scalar(
            select(SensorReading).where(
                SensorReading.session_id == test_ctx.session_id,
                SensorReading.data_source == "HARDWARE_WIFI",
            )
        )
        control_row = await session.scalar(
            select(SensorReading).where(SensorReading.session_id == control_ctx.session_id)
        )
        sim_row = await session.scalar(
            select(SensorReading).where(
                SensorReading.session_id == test_ctx.session_id,
                SensorReading.source_stream == "SIMULATOR",
            )
        )
        assert test_row is not None and control_row is not None and sim_row is not None
        assert test_row.source_stream == control_row.source_stream == "CLINICAL"
        assert sim_row.source_stream == "SIMULATOR"
        values_test = (
            test_row.ph_value,
            test_row.ros_umol,
            test_row.glucose_mmol,
            test_row.temp_c,
            test_row.humidity_pct,
            test_row.conductivity_ms,
        )
        values_control = (
            control_row.ph_value,
            control_row.ros_umol,
            control_row.glucose_mmol,
            control_row.temp_c,
            control_row.humidity_pct,
            control_row.conductivity_ms,
        )
        assert values_test == values_control
        assert test_row.ph_value == pytest.approx(6.60, abs=0.01)

    assert pipeline.normalizer.kalman_bank.snapshot_session(
        test_ctx.session_id
    ) == pipeline.normalizer.kalman_bank.snapshot_session(control_ctx.session_id)
    sim_snapshot = pipeline.normalizer.kalman_bank.snapshot_session(
        test_ctx.session_id, "SIMULATOR"
    )
    assert sim_snapshot["ph"] == pytest.approx(8.10, abs=0.01)
    assert (
        pipeline.normalizer.kalman_bank.snapshot_session(control_ctx.session_id, "SIMULATOR") == {}
    )


async def test_p0_03_alternating_same_seq_no_has_independent_epochs_and_kalman(
    db_manager: DatabaseManager,
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=4)
    ctx = await create_clean_clinical_wound(db_manager, suffix="ALT", started_at=started)
    pipeline = TelemetryPipeline()

    frames = [
        (DataSource.SIMULATOR, 1, 10, 8.10),
        (DataSource.HARDWARE_WIFI, 1, 20, 6.60),
        (DataSource.SIMULATOR, 2, 30, 8.20),
        (DataSource.HARDWARE_WIFI, 2, 40, 6.70),
    ]
    for source, seq_no, minutes, ph in frames:
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                data_source=source,
                seq_no=seq_no,
                captured_at=started + timedelta(minutes=minutes),
                ph=ph,
            ),
        )
        assert response.accepted and not response.deduplicated

    async with db_manager.sessionmaker() as session:
        rows = list(
            (
                await session.scalars(
                    select(SensorReading)
                    .where(SensorReading.session_id == ctx.session_id)
                    .order_by(SensorReading.id.asc())
                )
            ).all()
        )
        assert [row.source_stream for row in rows] == [
            "SIMULATOR",
            "CLINICAL",
            "SIMULATOR",
            "CLINICAL",
        ]
        assert [(row.seq_no, row.seq_epoch) for row in rows] == [(1, 0), (1, 0), (2, 0), (2, 0)]

    bank = pipeline.normalizer.kalman_bank
    clinical_ph = bank.snapshot_session(ctx.session_id)["ph"]
    simulator_ph = bank.snapshot_session(ctx.session_id, "SIMULATOR")["ph"]
    assert clinical_ph < 6.8
    assert simulator_ph > 8.0

    # Advance the simulator 16-bit generation independently (wrap/restart detection).
    for seq_no, minutes in ((300, 50), (1, 60)):
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                data_source=DataSource.SIMULATOR,
                seq_no=seq_no,
                captured_at=started + timedelta(minutes=minutes),
                ph=8.30,
            ),
        )
        assert response.accepted and not response.deduplicated
    # The clinical stream keeps its own generation and sequence state untouched.
    for seq_no, minutes in ((300, 70), (1, 80)):
        response = await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                data_source=DataSource.HARDWARE_WIFI,
                seq_no=seq_no,
                captured_at=started + timedelta(minutes=minutes),
                ph=6.75,
            ),
        )
        assert response.accepted and not response.deduplicated

    async with db_manager.sessionmaker() as session:
        sim_epoch_one = await session.scalar(
            select(SensorReading.seq_epoch).where(
                SensorReading.session_id == ctx.session_id,
                SensorReading.source_stream == "SIMULATOR",
                SensorReading.seq_no == 1,
                SensorReading.seq_epoch == 1,
            )
        )
        clinical_epoch_one = await session.scalar(
            select(SensorReading.seq_epoch).where(
                SensorReading.session_id == ctx.session_id,
                SensorReading.source_stream == "CLINICAL",
                SensorReading.seq_no == 1,
                SensorReading.seq_epoch == 1,
            )
        )
        assert sim_epoch_one == 1 and clinical_epoch_one == 1


async def test_p0_03_first_clinical_after_late_simulator_is_authoritative(
    db_manager: DatabaseManager,
    test_settings: Settings,
) -> None:
    """Sim-first + later timestamp cannot make the first real frame out-of-order."""
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=4)
    ctx = await create_clean_clinical_wound(db_manager, suffix="LATE", started_at=started)
    pipeline = TelemetryPipeline()

    t_late = now - timedelta(minutes=45)
    t_real = now - timedelta(minutes=90)
    sim_resp = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            data_source=DataSource.SIMULATOR,
            seq_no=1,
            captured_at=t_late,
            ph=8.45,
            ros=460.0,
            glucose=19.5,
            temp=38.8,
            conductivity=16.0,
            battery_pct=19,
            battery_mv=3460,
        ),
    )
    assert sim_resp.accepted and not sim_resp.deduplicated
    assert sim_resp.kinetics is not None
    assert sim_resp.alerts_triggered > 0
    sim_stage = sim_resp.kinetics.wound_stage

    async with db_manager.sessionmaker() as session:
        device_before = await session.get(Device, ctx.device_id)
        wound_before = await session.get(Wound, ctx.wound_id)
        assert device_before is not None and wound_before is not None
        assert device_before.battery_pct == 19
        assert wound_before.current_stage == sim_stage
        alerts_after_sim = int(
            (
                await session.scalar(
                    select(func.count(Alert.id)).where(Alert.session_id == ctx.session_id)
                )
            )
            or 0
        )

    real_resp = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            data_source=DataSource.HARDWARE_WIFI,
            seq_no=1,
            captured_at=t_real,
            ph=6.75,
            ros=30.0,
            glucose=5.5,
            temp=36.5,
            conductivity=5.8,
            battery_pct=86,
            battery_mv=4010,
        ),
    )
    assert real_resp.accepted and not real_resp.deduplicated
    assert real_resp.alerts_triggered == 0
    assert real_resp.kinetics is not None
    assert real_resp.kinetics.wound_stage == "REMODELING"

    async with db_manager.sessionmaker() as session:
        device_after = await session.get(Device, ctx.device_id)
        wound_after = await session.get(Wound, ctx.wound_id)
        ms_after = await session.get(MonitoringSession, ctx.session_id)
        assert device_after is not None and wound_after is not None and ms_after is not None
        assert device_after.battery_pct == 86
        assert device_after.last_seen_at == t_real
        assert wound_after.current_stage == real_resp.kinetics.wound_stage
        assert ms_after.lacs_integral_source_mode == "CLINICAL"
        assert ms_after.lacs_last_assessed_at == t_real
        assert ms_after.lacs_last_assessment_id == real_resp.kinetics.id
        alerts_after_real = int(
            (
                await session.scalar(
                    select(func.count(Alert.id)).where(Alert.session_id == ctx.session_id)
                )
            )
            or 0
        )
        assert alerts_after_real == alerts_after_sim
        clinical_points = await _clinical_points(db_manager, ctx.session_id)
        expected = integrate_cumulative_lacs_release(clinical_points, session_started_at=started)
        assert ms_after.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
        assert ms_after.cumulative_lacs_release_pct > 0.0

        wound_model = await session.get(Wound, ctx.wound_id)
        assert wound_model is not None
        trend = await analyze_wound_trends(session, wound_id=ctx.wound_id, time_window_hours=24)
        assert trend.context_mode == "CLINICAL"
        assert trend.simulated_excluded_count == 1
        assert trend.series_points and trend.series_points[0]["data_source"] == "HARDWARE_WIFI"
        assert trend.metrics["ph"].latest < 7.0
        bundle = await execute_verified_pipeline(
            db_manager,
            wound=wound_model,
            question="请分析近24小时微环境趋势",
            current_user=DOCTOR,
            settings=test_settings,
        )
        ground_truth = bundle.ground_truth
        assert ground_truth.trend.context_mode == "CLINICAL"
        assert ground_truth.trend.simulated_excluded_count == 1
        assert ground_truth.trend.metrics["ph"].latest < 7.0

    snapshot_before_late_sim = dict(
        pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id)
    )
    late_sim_resp = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            data_source=DataSource.SIMULATOR,
            seq_no=2,
            captured_at=now - timedelta(minutes=30),
            ph=8.45,
            ros=460.0,
            glucose=19.5,
            temp=38.8,
            conductivity=16.0,
            battery_pct=20,
            battery_mv=3400,
            mux_channel_health={"ph": "OK", "ros": "OK", "glucose": "OK", "ide": "OK"},
        ),
    )
    assert late_sim_resp.accepted and not late_sim_resp.deduplicated
    assert late_sim_resp.alerts_triggered == 0
    assert (
        pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id) == snapshot_before_late_sim
    )

    async with db_manager.sessionmaker() as session:
        device_final = await session.get(Device, ctx.device_id)
        wound_final = await session.get(Wound, ctx.wound_id)
        ms_final = await session.get(MonitoringSession, ctx.session_id)
        assert device_final is not None and wound_final is not None and ms_final is not None
        assert device_final.battery_pct == 86
        assert device_final.last_seen_at == t_real
        assert wound_final.current_stage == "REMODELING"
        assert ms_final.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)
        assert ms_final.lacs_last_assessment_id == real_resp.kinetics.id
        alerts_final = int(
            (
                await session.scalar(
                    select(func.count(Alert.id)).where(Alert.session_id == ctx.session_id)
                )
            )
            or 0
        )
        assert alerts_final == alerts_after_real


async def test_p0_03_invalid_and_rollback_do_not_pollute_stream_kalman(
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = now_mysql_naive().replace(microsecond=0)
    started = now - timedelta(hours=3)
    ctx = await create_clean_clinical_wound(db_manager, suffix="INV", started_at=started)
    pipeline = TelemetryPipeline()
    first = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            seq_no=1,
            captured_at=started + timedelta(minutes=30),
            ph=6.75,
        ),
    )
    assert first.accepted and not first.deduplicated
    snapshot = dict(pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id))
    assert snapshot

    async with db_manager.sessionmaker() as session:
        before = await session.get(MonitoringSession, ctx.session_id)
        assert before is not None
        cum_before = before.cumulative_lacs_release_pct
        cursor_before = (
            before.lacs_integral_source_mode,
            before.lacs_last_assessed_at,
            before.lacs_last_assessment_id,
            before.lacs_last_release_rate_pct,
        )

    invalid = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            seq_no=2,
            captured_at=started + timedelta(minutes=60),
            mux_channel_health={"ph": "OPEN", "ros": "OK", "glucose": "OK", "ide": "OK"},
        ),
    )
    assert invalid.quality_status.value == "INVALID"
    assert invalid.alerts_triggered == 0
    assert pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id) == snapshot

    async with db_manager.sessionmaker() as session:
        after_invalid = await session.get(MonitoringSession, ctx.session_id)
        assert after_invalid is not None
        assert after_invalid.cumulative_lacs_release_pct == cum_before
        assert (
            after_invalid.lacs_integral_source_mode,
            after_invalid.lacs_last_assessed_at,
            after_invalid.lacs_last_assessment_id,
            after_invalid.lacs_last_release_rate_pct,
        ) == cursor_before

    original_kinetics = pipeline_module.run_kinetics_assessment

    async def _boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("injected phase16 rollback")

    monkeypatch.setattr(pipeline_module, "run_kinetics_assessment", _boom)
    with pytest.raises(RuntimeError, match="injected phase16 rollback"):
        await ingest_once(
            db_manager,
            pipeline,
            make_envelope(
                device_uid=ctx.device_uid,
                session_id=ctx.session_id,
                seq_no=3,
                captured_at=started + timedelta(minutes=90),
                ph=8.2,
                ros=260.0,
            ),
        )
    assert pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id) == snapshot
    monkeypatch.setattr(pipeline_module, "run_kinetics_assessment", original_kinetics)

    async with db_manager.sessionmaker() as session:
        after_rollback = await session.get(MonitoringSession, ctx.session_id)
        assert after_rollback is not None
        assert after_rollback.cumulative_lacs_release_pct == cum_before
        row_count = await session.scalar(
            select(func.count(SensorReading.id)).where(
                SensorReading.session_id == ctx.session_id,
                SensorReading.seq_no == 3,
            )
        )
        assert row_count == 0

    retry = await ingest_once(
        db_manager,
        pipeline,
        make_envelope(
            device_uid=ctx.device_uid,
            session_id=ctx.session_id,
            seq_no=3,
            captured_at=started + timedelta(minutes=90),
            ph=7.05,
        ),
    )
    assert retry.accepted and not retry.deduplicated
    assert pipeline.normalizer.kalman_bank.snapshot_session(ctx.session_id)["ph"] > snapshot["ph"]
