"""Offline unit tests for P0-06: data provenance & simulator isolation."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import (
    Alert,
    Device,
    MonitoringSession,
    Patch,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest
from app.schemas.common import DataSource
from app.services.ai.chart_builder import build_whitelisted_charts
from app.services.ai.healing_service import analyze_wound_healing
from app.services.ai.intent_router import IntentPlan
from app.services.ai.orchestrator import execute_verified_pipeline
from app.services.ai.trend_service import TrendAnalysisResult, analyze_wound_trends
from app.services.ai.verifier import ClinicalGroundTruth
from app.services.alert_service import list_alerts_for_user
from app.services.clinical_service import create_monitoring_session, list_patients_for_user
from app.services.data_provenance import (
    resolve_series_provenance,
    resolve_telemetry_context,
)
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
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


def _make_envelope(
    *,
    device_uid: str,
    seq_no: int,
    captured_at: Any,
    data_source: DataSource,
    ph: float = 6.80,
    ros: float = 35.0,
    glucose: float = 5.6,
    temp: float = 36.5,
    conductivity: float = 5.8,
    battery_pct: int = 86,
    battery_mv: int = 4010,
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
        data_source=data_source,
        payload_format="hex20",
        raw_hex=raw_hex,
        session_id=session_id,
        captured_at=captured_at,
        received_at=captured_at,
    )


async def _create_clean_clinical_wound(
    db_manager: DatabaseManager,
    *,
    code_suffix: str,
) -> tuple[Wound, Device, MonitoringSession]:
    """Create an isolated wound + device + unused patch + ACTIVE session with zero seed data."""
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        if await session.get(User, _DOCTOR.user_id) is None:
            session.add(
                User(
                    id=_DOCTOR.user_id,
                    username=_DOCTOR.username,
                    full_name=_DOCTOR.full_name,
                    role=_DOCTOR.role.value,
                    password_hash="!",
                )
            )
        patient = Patient(
            patient_code=f"PAT-P006-{code_suffix}",
            name=f"测试患者-{code_suffix}",
            age=58,
            gender="男",
            ward="内分泌科",
            baseline_glucose=7.2,
            attending_doctor="林舒言",
            care_mode="CLINICAL",
        )
        session.add(patient)
        await session.flush()

        wound = Wound(
            patient_id=patient.id,
            wound_code=f"WD-P006-{code_suffix}",
            wound_type="DIABETIC_FOOT",
            wound_site="右足底",
            initial_area_cm2=6.0,
            current_stage="PROLIFERATION",
            onset_date=now - timedelta(days=7),
        )
        device = Device(
            device_uid=f"ESP32-P006-{code_suffix}",
            firmware_version="v2.4.1-MXene",
            comm_mode="WIFI_MQTT",
            battery_pct=90,
            battery_mv=4060,
            last_seen_at=now - timedelta(hours=3),
            is_online=True,
        )
        patch = Patch(
            patch_sn=f"PATCH-P006-{code_suffix}",
            batch_no="B2026-P006",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add_all([wound, device, patch])
        await session.flush()

        sess_resp = await create_monitoring_session(
            session,
            _DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=patch.id,
                end_reason="PATCH_CHANGE",
            ),
        )
        ms = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == sess_resp.id)
        )
        assert ms is not None
        ms.started_at = now - timedelta(hours=2)
        await session.commit()
        await session.refresh(wound)
        await session.refresh(device)
        await session.refresh(ms)
        return wound, device, ms


async def test_p0_06_simulator_injection_isolated_from_real_clinical_session(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 1: Injecting SIMULATOR infection into real session cannot pollute clinical state."""
    wound, device, ms = await _create_clean_clinical_wound(db_manager, code_suffix="S1")

    class _SpyWS:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def accept(self) -> None:
            pass

        async def send_json(self, data: dict[str, Any]) -> None:
            self.sent.append(data)

    spy_ws = _SpyWS()
    pipeline = TelemetryPipeline()
    await pipeline.broker.connect(spy_ws, _DOCTOR)  # type: ignore[arg-type]

    t1 = ms.started_at + timedelta(minutes=30)
    t2 = ms.started_at + timedelta(minutes=60)
    t3 = ms.started_at + timedelta(minutes=90)

    # 1. Ingest 2 real HARDWARE_WIFI calm readings (PROLIFERATION / REMODELING, battery 86%)
    for seq_no, ts in ((1, t1), (2, t2)):
        async with db_manager.sessionmaker() as session:
            resp = await pipeline.ingest(
                session,
                _make_envelope(
                    device_uid=device.device_uid,
                    seq_no=seq_no,
                    captured_at=ts,
                    data_source=DataSource.HARDWARE_WIFI,
                    ph=6.80,
                    ros=35.0,
                    glucose=5.6,
                    temp=36.5,
                    conductivity=5.8,
                    battery_pct=86,
                    battery_mv=4010,
                    session_id=ms.id,
                ),
            )
            assert resp.accepted and not resp.deduplicated

    async with db_manager.sessionmaker() as session:
        ms_before = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == ms.id)
        )
        dev_before = await session.scalar(select(Device).where(Device.id == device.id))
        w_before = await session.scalar(select(Wound).where(Wound.id == wound.id))
        alerts_before = int(
            (await session.scalar(select(func.count(Alert.id)).where(Alert.session_id == ms.id)))
            or 0
        )
        assert ms_before is not None and dev_before is not None and w_before is not None
        cum_before = ms_before.cumulative_lacs_release_pct
        batt_before = dev_before.battery_pct
        last_seen_before = dev_before.last_seen_at
        stage_before = w_before.current_stage
        patients_before = await list_patients_for_user(session, _DOCTOR)
        summary_before = patients_before[0].wounds[0]
        assert summary_before.latest_kinetics is not None
        risk_before = summary_before.latest_kinetics.risk_score

    kalman_before = dict(pipeline.normalizer.kalman_bank.snapshot_session(ms.id))
    ws_count_before = len(spy_ws.sent)

    # 2. Inject extreme SIMULATOR bacterial infection frame (pH 8.45, ROS 480, low battery 20%)
    async with db_manager.sessionmaker() as session:
        sim_resp = await pipeline.ingest(
            session,
            _make_envelope(
                device_uid=device.device_uid,
                seq_no=3,
                captured_at=t3,
                data_source=DataSource.SIMULATOR,
                ph=8.45,
                ros=480.0,
                glucose=20.0,
                temp=38.9,
                conductivity=16.5,
                battery_pct=20,
                battery_mv=3500,
                session_id=ms.id,
            ),
        )
        assert sim_resp.accepted and sim_resp.alerts_triggered == 0

    # 3. Verify: raw SIMULATOR row IS immutably persisted, while ALL clinical states stay untouched
    assert len(spy_ws.sent) == ws_count_before
    assert pipeline.normalizer.kalman_bank.snapshot_session(ms.id) == kalman_before

    async with db_manager.sessionmaker() as session:
        sim_row = await session.scalar(
            select(SensorReading).where(
                SensorReading.session_id == ms.id, SensorReading.seq_no == 3
            )
        )
        assert sim_row is not None and sim_row.data_source == "SIMULATOR"

        ms_after = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == ms.id)
        )
        dev_after = await session.scalar(select(Device).where(Device.id == device.id))
        w_after = await session.scalar(select(Wound).where(Wound.id == wound.id))
        alerts_after = int(
            (await session.scalar(select(func.count(Alert.id)).where(Alert.session_id == ms.id)))
            or 0
        )
        assert ms_after is not None and dev_after is not None and w_after is not None
        assert ms_after.cumulative_lacs_release_pct == pytest.approx(cum_before, abs=1e-9)
        assert dev_after.battery_pct == batt_before
        assert dev_after.last_seen_at == last_seen_before
        assert w_after.current_stage == stage_before
        assert alerts_after == alerts_before

        # Wound summary isolates out the SIMULATOR reading/kinetics/alerts
        patients_after = await list_patients_for_user(session, _DOCTOR)
        summary_after = patients_after[0].wounds[0]
        assert summary_after.latest_valid_reading is not None
        assert summary_after.latest_valid_reading.data_source == "HARDWARE_WIFI"
        assert summary_after.latest_kinetics is not None
        assert summary_after.latest_kinetics.risk_score == risk_before

        # AI trend analysis isolates to CLINICAL context and excludes the SIMULATOR spike
        trend = await analyze_wound_trends(session, wound_id=wound.id, time_window_hours=24)
        assert trend.context_mode == "CLINICAL"
        assert trend.has_mixed_sources is True
        assert trend.simulated_excluded_count == 1
        assert trend.valid_count == 2
        assert trend.real_valid_count == 2
        assert trend.metrics["ph"].latest < 7.0
        assert trend.metrics["ros"].latest < 50.0


async def test_p0_06_simulator_cannot_pad_real_24h_valid_sample_threshold(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 2: 1 real VALID + 2 SIMULATOR VALID still yields valid_count == 1 (< 3)."""
    wound, device, ms = await _create_clean_clinical_wound(db_manager, code_suffix="S2")
    pipeline = TelemetryPipeline()

    # Add 2 clinician measurements >24h apart so the ONLY failing gate is 24h valid telemetry
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        session.add_all(
            [
                WoundMeasurement(
                    wound_id=wound.id,
                    measured_at=now - timedelta(days=3),
                    area_cm2=6.0,
                    depth_mm=2.5,
                    exudate_level="MODERATE",
                    granulation_pct=40.0,
                    stage_label="INFLAMMATION",
                    data_source="CLINICIAN_ENTRY",
                ),
                WoundMeasurement(
                    wound_id=wound.id,
                    measured_at=now - timedelta(hours=12),
                    area_cm2=4.5,
                    depth_mm=1.8,
                    exudate_level="LOW",
                    granulation_pct=65.0,
                    stage_label="PROLIFERATION",
                    data_source="CLINICIAN_ENTRY",
                ),
            ]
        )
        await session.commit()

    # 1 real reading + 2 simulator readings within 24h
    t_real = ms.started_at + timedelta(minutes=30)
    async with db_manager.sessionmaker() as session:
        await pipeline.ingest(
            session,
            _make_envelope(
                device_uid=device.device_uid,
                seq_no=1,
                captured_at=t_real,
                data_source=DataSource.HARDWARE_BLE,
                session_id=ms.id,
            ),
        )
    for idx in (2, 3):
        async with db_manager.sessionmaker() as session:
            await pipeline.ingest(
                session,
                _make_envelope(
                    device_uid=device.device_uid,
                    seq_no=idx,
                    captured_at=t_real + timedelta(minutes=idx * 10),
                    data_source=DataSource.SIMULATOR,
                    session_id=ms.id,
                ),
            )

    bundle = await execute_verified_pipeline(
        db_manager,
        wound=wound,
        question="请预测该创面的愈合周期并分析微环境趋势",
        current_user=_DOCTOR,
        settings=test_settings,
    )
    assert bundle.ground_truth.trend.context_mode == "CLINICAL"
    assert bundle.ground_truth.trend.recent_24h_valid_count == 1
    assert bundle.ground_truth.trend.simulated_excluded_count == 2
    assert bundle.ground_truth.healing.forecast_eligible is False
    assert any(
        "不足 3 条" in item for item in bundle.ground_truth.healing.missing_sufficiency_items
    )


async def test_p0_06_pure_sim_real_only_vs_demo_mode_preserved(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 3: Pure-SIM wound has 0 real samples under real_only, yet demo mode works fully."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id.asc()))).all())
        demo_wound = wounds[0]

        # Under strict real_only policy, pure-SIM wound has 0 valid samples and no risk score
        trend_real_only = await analyze_wound_trends(
            session, wound_id=demo_wound.id, time_window_hours=48, source_policy="real_only"
        )
        assert trend_real_only.context_mode == "CLINICAL"
        assert trend_real_only.valid_count == 0
        assert trend_real_only.recent_24h_valid_count == 0
        assert trend_real_only.simulated_excluded_count > 0

        healing_real_only = await analyze_wound_healing(
            session, wound_id=demo_wound.id, source_policy="real_only"
        )
        assert healing_real_only.latest_risk_score is None
        assert healing_real_only.kinetics_series == []

        # Under default auto demo mode, seeded SIMULATOR data & alerts work with is_simulated=True
        trend_demo = await analyze_wound_trends(
            session, wound_id=demo_wound.id, time_window_hours=48
        )
        assert trend_demo.context_mode == "DEMO_SIMULATION"
        assert trend_demo.valid_count > 0

        alerts = await list_alerts_for_user(session, _DOCTOR, wound_id=demo_wound.id)
        threshold_alerts = [a for a in alerts if a.alert_type == "THRESHOLD"]
        assert len(threshold_alerts) >= 1
        assert all(
            a.data_source == "SIMULATOR" and a.is_simulated is True for a in threshold_alerts
        )

    # Full demo AI pipeline + simulator injection remain functional
    demo_bundle = await execute_verified_pipeline(
        db_manager,
        wound=demo_wound,
        question="分析近 48 小时微环境趋势",
        current_user=_DOCTOR,
        settings=test_settings,
    )
    assert demo_bundle.ground_truth.trend.context_mode == "DEMO_SIMULATION"
    trend_charts = [c for c in demo_bundle.charts if c["chart_type"] == "microenv_trend"]
    assert len(trend_charts) == 1
    assert trend_charts[0]["provenance"] == "SIMULATED"

    # Simulator adapter still injects all 4 scenarios on pure-SIM demo session
    sim = SimulatorAdapter(TelemetryPipeline())
    from app.schemas.telemetry import SimulatorInjectRequest

    async with db_manager.sessionmaker() as session:
        sim_res = await sim.inject_once(
            session,
            SimulatorInjectRequest(device_uid="ESP32-WM-101", scenario="BACTERIAL_INFECTION"),
        )
        assert sim_res.accepted and sim_res.reading is not None
        assert sim_res.reading.data_source == "SIMULATOR"


async def test_p0_06_measurement_isolation_and_simulated_measurement_provenance(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 4: 1 CLINICIAN_ENTRY + 1 SIMULATOR won't trigger forecast; pure SIM -> SIMULATED."""
    # Case A: 1 CLINICIAN_ENTRY + 1 SIMULATOR >24h apart -> must NOT combine to 2 measurements
    wound_a, _dev_a, _ms_a = await _create_clean_clinical_wound(db_manager, code_suffix="S4A")
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        session.add_all(
            [
                WoundMeasurement(
                    wound_id=wound_a.id,
                    measured_at=now - timedelta(days=4),
                    area_cm2=6.0,
                    depth_mm=2.5,
                    exudate_level="MODERATE",
                    granulation_pct=35.0,
                    stage_label="INFLAMMATION",
                    data_source="SIMULATOR",
                ),
                WoundMeasurement(
                    wound_id=wound_a.id,
                    measured_at=now - timedelta(hours=6),
                    area_cm2=4.2,
                    depth_mm=1.6,
                    exudate_level="LOW",
                    granulation_pct=62.0,
                    stage_label="PROLIFERATION",
                    data_source="CLINICIAN_ENTRY",
                ),
            ]
        )
        await session.commit()

        healing_a = await analyze_wound_healing(
            session, wound_id=wound_a.id, recent_24h_valid_readings=5
        )
        assert healing_a.measurement_count == 1
        assert healing_a.simulated_measurements_excluded == 1
        assert healing_a.measurement_provenance == "MANUAL_ENTRY"
        assert healing_a.forecast_eligible is False
        assert healing_a.predicted_healing_days is None

    # Case B: Pure SIMULATOR measurements -> chart provenance MUST be "SIMULATED", not MANUAL_ENTRY
    wound_b, _dev_b, _ms_b = await _create_clean_clinical_wound(db_manager, code_suffix="S4B")
    async with db_manager.sessionmaker() as session:
        session.add_all(
            [
                WoundMeasurement(
                    wound_id=wound_b.id,
                    measured_at=now - timedelta(days=3),
                    area_cm2=7.0,
                    depth_mm=3.0,
                    exudate_level="MODERATE",
                    granulation_pct=30.0,
                    stage_label="INFLAMMATION",
                    data_source="SIMULATOR",
                ),
                WoundMeasurement(
                    wound_id=wound_b.id,
                    measured_at=now - timedelta(hours=6),
                    area_cm2=5.2,
                    depth_mm=2.1,
                    exudate_level="LOW",
                    granulation_pct=55.0,
                    stage_label="PROLIFERATION",
                    data_source="SIMULATOR",
                ),
            ]
        )
        await session.commit()

        healing_b = await analyze_wound_healing(
            session, wound_id=wound_b.id, recent_24h_valid_readings=5
        )
        assert healing_b.measurement_count == 2
        assert healing_b.measurement_provenance == "SIMULATED"

        gt_b = ClinicalGroundTruth(
            wound_id=wound_b.id,
            wound_code=wound_b.wound_code,
            wound_type=wound_b.wound_type,
            wound_site=wound_b.wound_site,
            role=UserRole.DOCTOR,
            intent=IntentPlan(recommended_charts=["area_healing"]),
            trend=TrendAnalysisResult(
                wound_id=wound_b.id,
                time_window_hours=48,
                valid_count=0,
                suspect_count=0,
                invalid_excluded_count=0,
                recent_24h_valid_count=0,
                span_hours=0.0,
            ),
            healing=healing_b,
        )
        charts_b = build_whitelisted_charts(gt_b)
        assert len(charts_b) == 1
        assert charts_b[0]["provenance"] == "SIMULATED"
        assert "仿真演示测量" in charts_b[0]["subtitle"]


async def test_p0_06_mixed_vs_isolated_chart_provenance(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Scenario 5: Mixed series -> MIXED (never LIVE_DEVICE); clinical isolated -> LIVE_DEVICE."""
    # Direct policy verification
    assert resolve_series_provenance(["SIMULATOR", "SIMULATOR", "HARDWARE_WIFI"]) == "MIXED"
    assert resolve_series_provenance(["HARDWARE_WIFI", "HARDWARE_BLE"]) == "LIVE_DEVICE"
    assert resolve_series_provenance(["MANUAL", "HARDWARE_WIFI"]) == "MIXED"
    assert resolve_telemetry_context(["SIMULATOR", "HARDWARE_WIFI"])[0] == "CLINICAL"

    wound, device, ms = await _create_clean_clinical_wound(db_manager, code_suffix="S5")
    pipeline = TelemetryPipeline()

    # Ingest 3 SIMULATOR readings first, then 1 HARDWARE_WIFI reading
    base = ms.started_at + timedelta(minutes=10)
    for seq_no in (1, 2, 3):
        async with db_manager.sessionmaker() as session:
            await pipeline.ingest(
                session,
                _make_envelope(
                    device_uid=device.device_uid,
                    seq_no=seq_no,
                    captured_at=base + timedelta(minutes=seq_no * 10),
                    data_source=DataSource.SIMULATOR,
                    session_id=ms.id,
                ),
            )
    async with db_manager.sessionmaker() as session:
        await pipeline.ingest(
            session,
            _make_envelope(
                device_uid=device.device_uid,
                seq_no=4,
                captured_at=base + timedelta(minutes=50),
                data_source=DataSource.HARDWARE_WIFI,
                session_id=ms.id,
            ),
        )

    # 1. Under CLINICAL auto-isolation, SIMULATOR points are excluded -> pure LIVE_DEVICE chart
    async with db_manager.sessionmaker() as session:
        trend = await analyze_wound_trends(session, wound_id=wound.id, time_window_hours=24)
        healing = await analyze_wound_healing(session, wound_id=wound.id)

    assert trend.context_mode == "CLINICAL"
    assert trend.has_mixed_sources is True
    assert trend.simulated_excluded_count == 3
    assert len(trend.series_points) == 1
    assert trend.series_points[0]["data_source"] == "HARDWARE_WIFI"

    gt_isolated = ClinicalGroundTruth(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        role=UserRole.DOCTOR,
        intent=IntentPlan(recommended_charts=["microenv_trend"]),
        trend=trend,
        healing=healing,
    )
    isolated_charts = build_whitelisted_charts(gt_isolated)
    assert isolated_charts[0]["provenance"] == "LIVE_DEVICE"

    # 2. If a series contains mixed SIMULATOR + HARDWARE_WIFI points -> MIXED (never LIVE_DEVICE)
    mixed_trend = trend.model_copy(
        update={
            "latest_data_source": "HARDWARE_WIFI",
            "series_points": [
                {
                    "recorded_at": "12-18 10:00",
                    "data_source": "SIMULATOR",
                    "quality_status": "VALID",
                    "ph": 7.1,
                    "ros": 45.0,
                    "temp": 36.6,
                },
                {
                    "recorded_at": "12-18 10:10",
                    "data_source": "SIMULATOR",
                    "quality_status": "VALID",
                    "ph": 7.2,
                    "ros": 50.0,
                    "temp": 36.7,
                },
                {
                    "recorded_at": "12-18 10:20",
                    "data_source": "HARDWARE_WIFI",
                    "quality_status": "VALID",
                    "ph": 6.8,
                    "ros": 32.0,
                    "temp": 36.5,
                },
            ],
        }
    )
    gt_mixed = gt_isolated.model_copy(update={"trend": mixed_trend})
    mixed_charts = build_whitelisted_charts(gt_mixed)
    assert mixed_charts[0]["provenance"] == "MIXED"
    assert "混合来源" in mixed_charts[0]["subtitle"]
    assert "SIMULATOR" in mixed_charts[0]["subtitle"]
    assert "HARDWARE_WIFI" in mixed_charts[0]["subtitle"]


async def test_p0_06_alerts_api_exposes_provenance_and_sos_is_not_simulated(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Verify AlertResponse exposes `data_source` and `is_simulated` for THRESHOLD vs SOS."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        patients = (await client.get("/api/v1/patients", headers=headers)).json()
        wound_id = patients[0]["wounds"][0]["id"]

        sos_resp = await client.post(
            f"/api/v1/wounds/{wound_id}/sos",
            headers=headers,
            json={"symptom_tags": ["红肿"], "note": "测试 SOS 来源"},
        )
        assert sos_resp.status_code == 201
        sos_body = sos_resp.json()
        assert sos_body["data_source"] == "PATIENT_SOS"
        assert sos_body["is_simulated"] is False

        alerts_resp = await client.get("/api/v1/alerts", headers=headers)
        assert alerts_resp.status_code == 200
        alerts = alerts_resp.json()
        by_type = {a["alert_type"]: a for a in alerts}
        assert by_type["SOS"]["data_source"] == "PATIENT_SOS"
        assert by_type["SOS"]["is_simulated"] is False
        assert by_type["THRESHOLD"]["data_source"] == "SIMULATOR"
        assert by_type["THRESHOLD"]["is_simulated"] is True
