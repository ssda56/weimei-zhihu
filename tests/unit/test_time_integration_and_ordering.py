"""Unit tests for P0-05 (time-based LACS integration) & P1-04 (ordering/stage precedence)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import Alert, Device, KineticsAssessment, MonitoringSession, Patch, Wound
from app.models.base import MYSQL_TZ, now_mysql_naive
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.consumers.analytics import (
    KINETICS_MODEL_VERSION,
    compute_lacs_zfms_kinetics,
    integrate_cumulative_lacs_release,
)
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals
from app.services.telemetry.pipeline import TelemetryPipeline


async def _auth_headers(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_p0_05_sampling_frequency_invariance_and_edge_cases() -> None:
    """P0-05: 24h trapezoidal LACS integral is invariant across 2h/30m/5m/3s sampling rates."""
    baseline = compute_lacs_zfms_kinetics(
        ph_value=6.75,
        ros_umol=30.0,
        glucose_mmol=5.5,
        temp_c=36.5,
        humidity_pct=65.0,
        conductivity_ms=5.8,
    )
    baseline_rate = float(baseline["lacs_release_rate_pct"])
    assert baseline_rate == 26.5

    t0 = datetime(2026, 12, 18, 0, 0, 0)

    # 1. Identical 24h window across 2h (12), 30m (48), 5m (288), and 3s (28800) sampling
    for step_seconds, count in (
        (7200, 12),
        (1800, 48),
        (300, 288),
        (3, 28800),
    ):
        pts = [
            (t0 + timedelta(seconds=step_seconds * (i + 1)), i + 1, baseline_rate)
            for i in range(count)
        ]
        result = integrate_cumulative_lacs_release(pts, session_started_at=t0)
        assert abs(result - 26.5) <= 0.05, f"step={step_seconds}s gave {result}"

    # 2. High-frequency 3s sampling over 7.6 min (152 frames = 456s) neither stalls nor hits 100%
    hf_pts = [(t0 + timedelta(seconds=3 * (i + 1)), i + 1, baseline_rate) for i in range(152)]
    hf_total = integrate_cumulative_lacs_release(hf_pts, session_started_at=t0)
    expected_hf = baseline_rate * (456.0 / 3600.0 / 24.0)
    assert hf_total == pytest.approx(expected_hf, abs=1e-6)
    assert 0.10 < hf_total < 0.20

    # 3. Duplicate timestamps do not double-accumulate
    dup_ts_pts = [
        (t0 + timedelta(hours=1), 1, 26.5),
        (t0 + timedelta(hours=1), 2, 26.5),
        (t0 + timedelta(hours=1), 3, 26.5),
        (t0 + timedelta(hours=2), 4, 26.5),
    ]
    assert integrate_cumulative_lacs_release(dup_ts_pts, session_started_at=t0) == pytest.approx(
        26.5 * (2.0 / 24.0), abs=1e-6
    )

    # 4. Long offline outage (> max_gap_hours=4.0, e.g., 12h) contributes 0 across the gap
    gap_pts = [
        (t0 + timedelta(hours=2), 1, 26.5),
        (t0 + timedelta(hours=14), 2, 26.5),  # 12h offline gap -> ignored
        (t0 + timedelta(hours=16), 3, 26.5),  # 2h valid interval
    ]
    assert integrate_cumulative_lacs_release(gap_pts, session_started_at=t0) == pytest.approx(
        26.5 * (4.0 / 24.0), abs=1e-6
    )

    # 5. First observation beyond max_gap_hours after session_started_at gets 0 for initial segment
    late_start_pts = [
        (t0 + timedelta(hours=6), 1, 26.5),
        (t0 + timedelta(hours=8), 2, 26.5),
    ]
    assert integrate_cumulative_lacs_release(
        late_start_pts, session_started_at=t0
    ) == pytest.approx(26.5 * (2.0 / 24.0), abs=1e-6)

    # 6. Empty input and permutation invariance (out-of-order equals in-order)
    assert integrate_cumulative_lacs_release([], session_started_at=t0) == 0.0
    mixed = [
        (t0 + timedelta(hours=3), 3, 40.0),
        (t0 + timedelta(hours=1), 1, 26.5),
        (t0 + timedelta(hours=2), 2, 60.0),
    ]
    assert integrate_cumulative_lacs_release(
        mixed, session_started_at=t0
    ) == integrate_cumulative_lacs_release(list(reversed(mixed)), session_started_at=t0)


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p0_05_pipeline_invalid_dedup_session_isolation_and_seed_consistency(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """P0-05: Seed matches integrator; INVALID/dedup add 0; new patch session resets to 0."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    # 1. Every seeded session's cumulative_lacs_release_pct matches the time integrator
    async with db_manager.sessionmaker() as session:
        seeded_sessions = list((await session.scalars(select(MonitoringSession))).all())
        assert len(seeded_sessions) == 4
        for ms in seeded_sessions:
            rows = (
                await session.execute(
                    select(
                        KineticsAssessment.assessed_at,
                        KineticsAssessment.id,
                        KineticsAssessment.lacs_release_rate_pct,
                    )
                    .where(
                        KineticsAssessment.session_id == ms.id,
                        KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
                    )
                    .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
                )
            ).all()
            expected = integrate_cumulative_lacs_release(
                [(r[0], int(r[1]), float(r[2])) for r in rows],
                session_started_at=ms.started_at,
            )
            assert ms.cumulative_lacs_release_pct == pytest.approx(expected, abs=1e-9)

        # Add an extra UNUSED patch for a clean new session
        spare = Patch(
            patch_sn="WM-P005-SPARE-001",
            batch_no="B2026-P005",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare)
        await session.commit()
        spare_id = spare.id

    app = create_app(settings=test_settings, db=db_manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _auth_headers(client, "dr.lin", "WeimeiDoctor#2026")
        patients = (await client.get("/api/v1/patients", headers=doc_headers)).json()
        wound = patients[3]["wounds"][0]
        old_sess = wound["active_session"]
        assert old_sess["cumulative_lacs_release_pct"] > 10.0

        # 2. Swap patch -> new session starts strictly at 0.0 (isolated from old session)
        swap = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound["id"],
                "device_id": old_sess["device_id"],
                "patch_id": spare_id,
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert swap.status_code == 201, swap.text
        new_sid: int = swap.json()["id"]
        assert swap.json()["cumulative_lacs_release_pct"] == 0.0

        async with db_manager.sessionmaker() as session:
            new_ms = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == new_sid)
            )
            assert new_ms is not None
            t_start = new_ms.started_at

        raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
            ph_value=6.75,
            ros_umol=30.0,
            glucose_mmol=5.5,
            conductivity_ms=5.8,
        )
        hex_1h = encode_hex20_frame(
            seq_no=7001,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=raw_ide,
            temp_c=36.5,
        )
        r1 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": old_sess["device_uid"],
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_1h,
                "captured_at": (t_start + timedelta(hours=1)).isoformat(),
                "received_at": (t_start + timedelta(hours=1)).isoformat(),
            },
        )
        assert r1.status_code == 200 and r1.json()["session_id"] == new_sid

        async with db_manager.sessionmaker() as session:
            ms_after_1h = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == new_sid)
            )
            assert ms_after_1h is not None
            cum_after_1h = ms_after_1h.cumulative_lacs_release_pct
            assert cum_after_1h == pytest.approx(26.5 * (1.0 / 24.0), abs=0.02)

        # 3. Duplicate seq_no must NOT increase cumulative_lacs_release_pct
        r_dup = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": old_sess["device_uid"],
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_1h,
                "captured_at": (t_start + timedelta(hours=1)).isoformat(),
                "received_at": (t_start + timedelta(hours=1)).isoformat(),
            },
        )
        assert r_dup.status_code == 200 and r_dup.json()["deduplicated"] is True

        # 4. INVALID reading at +2h must NOT increase cumulative_lacs_release_pct
        hex_inv = encode_hex20_frame(
            seq_no=7002,
            raw_ph_ocp_mv=raw_ph,
            raw_glucose_na=raw_glu,
            raw_ros_dpv_na=raw_ros,
            raw_ide_impedance_ohm=62000.0,
            temp_c=36.5,
            mux_channel_health={"glucose": "OK", "ros": "OK", "ph": "OPEN", "ide": "OPEN"},
        )
        r_inv = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": old_sess["device_uid"],
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_inv,
                "captured_at": (t_start + timedelta(hours=2)).isoformat(),
                "received_at": (t_start + timedelta(hours=2)).isoformat(),
            },
        )
        assert r_inv.status_code == 200 and r_inv.json()["quality_status"] == "INVALID"

        async with db_manager.sessionmaker() as session:
            ms_after_inv = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == new_sid)
            )
            assert ms_after_inv is not None
            assert ms_after_inv.cumulative_lacs_release_pct == cum_after_1h


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_04_same_session_out_of_order_backfill_isolation(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """P1-04: Out-of-order 08:00 frame after 10:00 persists & integrates without regressing live."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        spare = Patch(
            patch_sn="WM-P104-OOO-001",
            batch_no="B2026-P104",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare)
        await session.commit()
        spare_id = spare.id

    app = create_app(settings=test_settings, db=db_manager)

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
        wound = patients[2]["wounds"][0]
        old_sess = wound["active_session"]
        device_uid: str = old_sess["device_uid"]

        swap = await client.post(
            "/api/v1/monitoring-sessions",
            headers=doc_headers,
            json={
                "wound_id": wound["id"],
                "device_id": old_sess["device_id"],
                "patch_id": spare_id,
                "end_reason": "PATCH_CHANGE",
            },
        )
        assert swap.status_code == 201, swap.text
        active_sid: int = swap.json()["id"]

        # Place session start at t_0700 (after seeded now), with 08:00 and 10:00 inside window.
        base_now = now_mysql_naive().replace(microsecond=0)
        t_0700 = base_now + timedelta(minutes=5)
        t_0800 = t_0700 + timedelta(hours=1)
        t_1000 = t_0700 + timedelta(hours=3)
        async with db_manager.sessionmaker() as session:
            ms_row = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == active_sid)
            )
            assert ms_row is not None
            ms_row.started_at = t_0700
            await session.commit()

        # 1. Ingest 10:00 frame first: battery 80%, PROLIFERATION
        prolif_kin = compute_lacs_zfms_kinetics(
            ph_value=7.18,
            ros_umol=115.0,
            glucose_mmol=14.0,
            temp_c=37.6,
            humidity_pct=68.0,
            conductivity_ms=10.5,
        )
        assert prolif_kin["wound_stage"] == "PROLIFERATION"

        raw_ph_10, raw_glu_10, raw_ros_10, raw_ide_10 = physical_to_raw_signals(
            ph_value=7.18,
            ros_umol=115.0,
            glucose_mmol=14.0,
            conductivity_ms=10.5,
        )
        hex_1000 = encode_hex20_frame(
            seq_no=8002,
            raw_ph_ocp_mv=raw_ph_10,
            raw_glucose_na=raw_glu_10,
            raw_ros_dpv_na=raw_ros_10,
            raw_ide_impedance_ohm=raw_ide_10,
            temp_c=37.6,
            battery_pct=80,
            battery_mv=3960,
        )
        r_1000 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_1000,
                "captured_at": t_1000.isoformat(),
                "received_at": t_1000.isoformat(),
            },
        )
        assert r_1000.status_code == 200, r_1000.text
        assert r_1000.json()["session_id"] == active_sid

        kalman_after_1000 = dict(pipeline.normalizer.kalman_bank.snapshot_session(active_sid))
        ws_count_after_1000 = len(spy_ws.sent)
        assert ws_count_after_1000 >= 1

        async with db_manager.sessionmaker() as session:
            dev_10 = await session.scalar(select(Device).where(Device.device_uid == device_uid))
            w_10 = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            alerts_before = int(
                (
                    await session.scalar(
                        select(func.count(Alert.id)).where(Alert.session_id == active_sid)
                    )
                )
                or 0
            )
            assert dev_10 is not None and w_10 is not None
            assert dev_10.battery_pct == 80
            assert dev_10.last_seen_at == t_1000
            assert w_10.current_stage == "PROLIFERATION"

        # 2. Backfill out-of-order 08:00 frame: battery 95%, severe INFECTION & ROS=440
        raw_ph_08, raw_glu_08, raw_ros_08, raw_ide_08 = physical_to_raw_signals(
            ph_value=8.35,
            ros_umol=440.0,
            glucose_mmol=18.5,
            conductivity_ms=16.0,
        )
        hex_0800 = encode_hex20_frame(
            seq_no=8001,
            raw_ph_ocp_mv=raw_ph_08,
            raw_glucose_na=raw_glu_08,
            raw_ros_dpv_na=raw_ros_08,
            raw_ide_impedance_ohm=raw_ide_08,
            temp_c=38.7,
            battery_pct=95,
            battery_mv=4120,
        )
        r_0800 = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_BLE",
                "payload_format": "hex20",
                "raw_hex": hex_0800,
                "captured_at": t_0800.isoformat(),
                "received_at": (t_1000 + timedelta(minutes=2)).isoformat(),
            },
        )
        assert r_0800.status_code == 200, r_0800.text
        b_0800 = r_0800.json()
        assert b_0800["session_id"] == active_sid
        assert b_0800["deduplicated"] is False
        assert b_0800["alerts_triggered"] == 0
        assert b_0800["kinetics"] is not None
        assert b_0800["kinetics"]["wound_stage"] == "INFECTION"

        # Verify: NO WS push, NO Kalman pollution, NO device/stage regression, exact integration!
        assert len(spy_ws.sent) == ws_count_after_1000
        assert pipeline.normalizer.kalman_bank.snapshot_session(active_sid) == kalman_after_1000

        async with db_manager.sessionmaker() as session:
            dev_after = await session.scalar(select(Device).where(Device.device_uid == device_uid))
            w_after = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            ms_after = await session.scalar(
                select(MonitoringSession).where(MonitoringSession.id == active_sid)
            )
            alerts_after = int(
                (
                    await session.scalar(
                        select(func.count(Alert.id)).where(Alert.session_id == active_sid)
                    )
                )
                or 0
            )
            rows = (
                await session.execute(
                    select(
                        KineticsAssessment.assessed_at,
                        KineticsAssessment.id,
                        KineticsAssessment.lacs_release_rate_pct,
                    )
                    .where(
                        KineticsAssessment.session_id == active_sid,
                        KineticsAssessment.model_version == KINETICS_MODEL_VERSION,
                    )
                    .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
                )
            ).all()
            assert dev_after is not None and w_after is not None and ms_after is not None
            assert dev_after.battery_pct == 80
            assert dev_after.last_seen_at == t_1000
            assert w_after.current_stage == "PROLIFERATION"
            assert alerts_after == alerts_before
            assert len(rows) == 2
            expected_cum = integrate_cumulative_lacs_release(
                [(r[0], int(r[1]), float(r[2])) for r in rows],
                session_started_at=t_0700,
            )
            assert ms_after.cumulative_lacs_release_pct == pytest.approx(expected_cum, abs=1e-9)

        # 3. Historical readings API returns both 08:00 and 10:00 in ascending chronological order
        hist = await client.get(
            f"/api/v1/wounds/{wound['id']}/readings?session_id={active_sid}",
            headers=doc_headers,
        )
        assert hist.status_code == 200
        hist_rows = hist.json()
        assert [r["seq_no"] for r in hist_rows] == [8001, 8002]
        assert hist_rows[0]["recorded_at"] == t_0800.isoformat()
        assert hist_rows[1]["recorded_at"] == t_1000.isoformat()

        # 4. Retransmitting 08:00 is strictly idempotent
        r_0800_dup = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_BLE",
                "payload_format": "hex20",
                "raw_hex": hex_0800,
                "captured_at": t_0800.isoformat(),
                "received_at": (t_1000 + timedelta(minutes=3)).isoformat(),
            },
        )
        assert r_0800_dup.status_code == 200
        assert r_0800_dup.json()["deduplicated"] is True


@pytest.mark.usefixtures("elapsed_telemetry_shift")
async def test_p1_04_wound_stage_precedence_and_in_order_live_flow(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """P1-04: Old measurement won't regress stage; equal ts clinician wins; newer live advances."""
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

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
        wound = patients[1]["wounds"][0]
        active_sess = wound["active_session"]
        device_uid: str = active_sess["device_uid"]

        t_today = now_mysql_naive().replace(microsecond=0) + timedelta(minutes=10)
        t_3days_ago = t_today - timedelta(days=3)
        t_newer = t_today + timedelta(minutes=10)

        # 1. Clinician enters today's measurement (PROLIFERATION)
        m_today = await client.post(
            f"/api/v1/wounds/{wound['id']}/measurements",
            headers=doc_headers,
            json={
                "measured_at": t_today.isoformat(),
                "area_cm2": 3.5,
                "depth_mm": 1.2,
                "exudate_level": "LOW",
                "granulation_pct": 72.0,
                "stage_label": "PROLIFERATION",
                "notes": "今日随访肉芽生长良好",
            },
        )
        assert m_today.status_code == 201, m_today.text
        async with db_manager.sessionmaker() as session:
            w_row = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            assert w_row is not None and w_row.current_stage == "PROLIFERATION"

        # 2. Clinician backfills a 3-days-ago measurement (INFLAMMATION) -> MUST NOT regress stage
        m_old = await client.post(
            f"/api/v1/wounds/{wound['id']}/measurements",
            headers=doc_headers,
            json={
                "measured_at": t_3days_ago.isoformat(),
                "area_cm2": 4.8,
                "depth_mm": 2.1,
                "exudate_level": "MODERATE",
                "granulation_pct": 35.0,
                "stage_label": "INFLAMMATION",
                "notes": "补录三天前换药测量",
            },
        )
        assert m_old.status_code == 201, m_old.text
        async with db_manager.sessionmaker() as session:
            w_row = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            assert w_row is not None and w_row.current_stage == "PROLIFERATION"

        # 3. Telemetry at EXACT same timestamp t_today with INFLAMMATION -> clinician wins
        raw_ph_mid, raw_glu_mid, raw_ros_mid, raw_ide_mid = physical_to_raw_signals(
            ph_value=7.38,
            ros_umol=135.0,
            glucose_mmol=8.2,
            conductivity_ms=8.5,
        )
        hex_same_ts = encode_hex20_frame(
            seq_no=9001,
            raw_ph_ocp_mv=raw_ph_mid,
            raw_glucose_na=raw_glu_mid,
            raw_ros_dpv_na=raw_ros_mid,
            raw_ide_impedance_ohm=raw_ide_mid,
            temp_c=37.2,
            battery_pct=82,
            battery_mv=3980,
        )
        r_same = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_same_ts,
                "captured_at": t_today.isoformat(),
                "received_at": t_today.isoformat(),
            },
        )
        assert r_same.status_code == 200, r_same.text
        assert r_same.json()["kinetics"]["wound_stage"] == "INFLAMMATION"
        async with db_manager.sessionmaker() as session:
            w_row = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            assert w_row is not None and w_row.current_stage == "PROLIFERATION"

        # 4. Subsequent in-order live frame at newer timestamp t_newer advances stage, device & WS
        raw_ph_inf, raw_glu_inf, raw_ros_inf, raw_ide_inf = physical_to_raw_signals(
            ph_value=8.45,
            ros_umol=460.0,
            glucose_mmol=19.5,
            conductivity_ms=16.5,
        )
        ws_before = len(spy_ws.sent)
        hex_newer = encode_hex20_frame(
            seq_no=9002,
            raw_ph_ocp_mv=raw_ph_inf,
            raw_glucose_na=raw_glu_inf,
            raw_ros_dpv_na=raw_ros_inf,
            raw_ide_impedance_ohm=raw_ide_inf,
            temp_c=38.9,
            battery_pct=76,
            battery_mv=3920,
        )
        r_newer = await client.post(
            "/api/v1/telemetry/ingest",
            headers=doc_headers,
            json={
                "device_uid": device_uid,
                "data_source": "HARDWARE_WIFI",
                "payload_format": "hex20",
                "raw_hex": hex_newer,
                "captured_at": t_newer.isoformat(),
                "received_at": t_newer.isoformat(),
            },
        )
        assert r_newer.status_code == 200, r_newer.text
        assert r_newer.json()["alerts_triggered"] >= 1

        event_types = [msg["event"] for msg in spy_ws.sent[ws_before:]]
        assert "telemetry" in event_types
        assert "alert" in event_types

        async with db_manager.sessionmaker() as session:
            w_row = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            dev_row = await session.scalar(select(Device).where(Device.device_uid == device_uid))
            assert w_row is not None and dev_row is not None
            assert w_row.current_stage == "INFECTION"
            assert dev_row.battery_pct == 76
            assert dev_row.last_seen_at == t_newer

        # 5. Frontend sends UTC ISO string with trailing 'Z' (new Date().toISOString()) equal to
        #    t_newer in UTC+08:00 -> must convert to naive UTC+08:00 and win stage precedence!
        t_newer_utc_z = (
            t_newer.replace(tzinfo=MYSQL_TZ).astimezone(UTC).isoformat().replace("+00:00", "Z")
        )
        assert t_newer_utc_z.endswith("Z")
        m_utc_z = await client.post(
            f"/api/v1/wounds/{wound['id']}/measurements",
            headers=doc_headers,
            json={
                "measured_at": t_newer_utc_z,
                "area_cm2": 3.1,
                "depth_mm": 1.0,
                "exudate_level": "LOW",
                "granulation_pct": 78.0,
                "stage_label": "REMODELING",
                "notes": "前端 UTC Z 时间戳实时录入",
            },
        )
        assert m_utc_z.status_code == 201, m_utc_z.text
        assert m_utc_z.json()["measured_at"] == t_newer.isoformat()
        async with db_manager.sessionmaker() as session:
            w_row = await session.scalar(select(Wound).where(Wound.id == wound["id"]))
            assert w_row is not None and w_row.current_stage == "REMODELING"
