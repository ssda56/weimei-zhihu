"""Unit tests for P2-06: UTC+08:00 hourly-bucket today coverage & cross-session isolation."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole, create_access_token, hash_password
from app.main import create_app
from app.models import Device, MonitoringSession, Patch, Patient, SensorReading, User, Wound
from app.models.base import MYSQL_TZ
from app.schemas.clinical import MonitoringSessionCreateRequest
from app.services import clinical_service
from app.services.clinical_service import (
    _build_wound_summary,
    compute_today_valid_coverage_pct,
    create_monitoring_session,
)


async def _create_doctor_token(session: AsyncSession, *, suffix: str) -> TokenPayload:
    """Persist a DOCTOR user in `t_user` and return a TokenPayload backed by its real ID."""
    user = User(
        username=f"dr.cov.{suffix.lower()}",
        password_hash=hash_password("WeimeiDoctor#2026"),
        full_name="林舒言 副主任医师",
        role=UserRole.DOCTOR.value,
        linked_patient_id=None,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    return TokenPayload(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=UserRole.DOCTOR,
        linked_patient_id=user.linked_patient_id,
    )


async def _create_wound_fixture(
    session: AsyncSession,
    *,
    suffix: str,
    started_at: datetime,
    active: bool = True,
) -> tuple[Wound, Device, MonitoringSession]:
    """Create an isolated Patient + Wound + Device + Patch + MonitoringSession."""
    patient = Patient(
        patient_code=f"PAT-COV-{suffix}",
        name=f"覆盖率测试患者-{suffix}",
        age=55,
        gender="女",
        ward="内分泌科",
        baseline_glucose=6.8,
        attending_doctor="林舒言",
        care_mode="CLINICAL",
    )
    session.add(patient)
    await session.flush()

    wound = Wound(
        patient_id=patient.id,
        wound_code=f"WD-COV-{suffix}",
        wound_type="DIABETIC_FOOT",
        wound_site="左足背",
        initial_area_cm2=5.4,
        current_stage="PROLIFERATION",
        onset_date=started_at - timedelta(days=5),
    )
    device = Device(
        device_uid=f"ESP32-COV-{suffix}",
        firmware_version="v2.4.1-MXene",
        comm_mode="WIFI_MQTT",
        battery_pct=90,
        battery_mv=4050,
        last_seen_at=started_at,
        is_online=True,
    )
    patch = Patch(
        patch_sn=f"PATCH-COV-{suffix}",
        batch_no="B2026-COV",
        patch_model="CHRONIC",
        status="IN_USE" if active else "REPLACED",
    )
    session.add_all([wound, device, patch])
    await session.flush()

    ms = MonitoringSession(
        wound_id=wound.id,
        device_id=device.id,
        patch_id=patch.id,
        status="ACTIVE" if active else "CLOSED",
        started_at=started_at,
        ended_at=None if active else started_at + timedelta(hours=1),
        end_reason=None if active else "PATCH_CHANGE",
    )
    session.add(ms)
    await session.flush()
    return wound, device, ms


def _make_reading(
    *,
    session_id: int,
    seq_no: int,
    recorded_at: datetime,
    data_source: str = "HARDWARE_WIFI",
    quality_status: str = "VALID",
) -> SensorReading:
    """Build a SensorReading row with explicit timestamp, provenance, and quality status."""
    return SensorReading(
        session_id=session_id,
        seq_no=seq_no,
        recorded_at=recorded_at,
        ph_value=6.8,
        ros_umol=35.0,
        glucose_mmol=5.5,
        temp_c=36.5,
        humidity_pct=65.0,
        conductivity_ms=5.8,
        data_source=data_source,
        quality_status=quality_status,
    )


def test_compute_today_valid_coverage_pct_buckets_and_boundaries() -> None:
    """Pure function deduplicates hourly buckets within [day_start, now] and bounds 0..100."""
    now = datetime(2026, 12, 19, 15, 30, 0)

    # 0 buckets -> 0.0
    assert compute_today_valid_coverage_pct([], now=now) == 0.0

    # High-frequency 3s sampling (30 frames in 10:00..10:01:27) -> 1 bucket (4.2%)
    hf_timestamps = [
        datetime(2026, 12, 19, 10, 0, 0) + timedelta(seconds=3 * idx) for idx in range(30)
    ]
    assert compute_today_valid_coverage_pct(hf_timestamps, now=now) == 4.2

    # 5 buckets across exact lower/upper bounds, ignoring yesterday and future timestamps
    mixed_timestamps = [
        datetime(2026, 12, 18, 23, 55, 0),  # yesterday -> excluded
        datetime(2026, 12, 18, 23, 59, 59),  # yesterday -> excluded
        datetime(2026, 12, 19, 0, 0, 0),  # exact day_start -> hour 0
        datetime(2026, 12, 19, 1, 15, 0),  # hour 1
        datetime(2026, 12, 19, 1, 45, 0),  # duplicate hour 1
        datetime(2026, 12, 19, 5, 0, 0),  # hour 5
        datetime(2026, 12, 19, 12, 30, 0),  # hour 12
        now,  # exact upper bound -> hour 15
        now + timedelta(seconds=1),  # future -> excluded
        now + timedelta(hours=1),  # future -> excluded
    ]
    assert compute_today_valid_coverage_pct(mixed_timestamps, now=now) == 20.8

    # Timezone-aware UTC timestamps map to UTC+08:00 natural day before bucketing
    aware_timestamps = [
        datetime(2026, 12, 18, 15, 55, 0, tzinfo=UTC),  # 2026-12-18 23:55:00+08:00 -> yesterday
        datetime(2026, 12, 18, 16, 30, 0, tzinfo=UTC),  # 2026-12-19 00:30:00+08:00 -> hour 0
        datetime(2026, 12, 19, 1, 5, 0, tzinfo=MYSQL_TZ),  # 2026-12-19 01:05:00+08:00 -> hour 1
    ]
    assert compute_today_valid_coverage_pct(aware_timestamps, now=now) == 8.3

    # Full 24 hourly buckets -> 100.0
    end_of_day = datetime(2026, 12, 19, 23, 59, 59)
    full_day = [datetime(2026, 12, 19, hour, 20, 0) for hour in range(24)]
    assert compute_today_valid_coverage_pct(full_day, now=end_of_day) == 100.0


async def test_today_coverage_high_frequency_3s_sampling(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """30 VALID frames in 10:00-10:02 (3s interval) count as 1 hourly bucket (4.2%, not 100%)."""
    fixed_now = datetime(2026, 12, 19, 12, 0, 0)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        doctor = await _create_doctor_token(session, suffix="hf")
        wound, _device, ms = await _create_wound_fixture(
            session,
            suffix="HF",
            started_at=datetime(2026, 12, 19, 9, 0, 0),
        )
        base_ts = datetime(2026, 12, 19, 10, 0, 0)
        session.add_all(
            [
                _make_reading(
                    session_id=ms.id,
                    seq_no=idx + 1,
                    recorded_at=base_ts + timedelta(seconds=3 * idx),
                    data_source="HARDWARE_WIFI",
                    quality_status="VALID",
                )
                for idx in range(30)
            ]
        )
        await session.commit()

        summary = await _build_wound_summary(session, wound)
        assert summary.today_valid_coverage_pct == 4.2
        assert summary.today_valid_coverage_pct != 100.0

    # Verify HTTP API contract exposes the exact same value
    app = create_app(settings=test_settings, db=db_manager)
    token = create_access_token(doctor, test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/patients", headers=headers)
        assert resp.status_code == 200
        wounds_payload = resp.json()[0]["wounds"]
        assert len(wounds_payload) == 1
        assert wounds_payload[0]["today_valid_coverage_pct"] == 4.2


async def test_today_coverage_cross_session_patch_swap_and_no_active_session(
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Today coverage merges closed + active sessions for the same wound without losing history."""
    fixed_now = datetime(2026, 12, 19, 12, 0, 0)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        doctor = await _create_doctor_token(session, suffix="swap")
        wound, device, old_ms = await _create_wound_fixture(
            session,
            suffix="SWAP",
            started_at=datetime(2026, 12, 19, 0, 30, 0),
        )
        spare_patch = Patch(
            patch_sn="PATCH-COV-SWAP-NEW",
            batch_no="B2026-COV",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(spare_patch)
        await session.flush()

        # Old session records VALID frames at 01:00, 02:00, 03:00
        for seq_no, hour in ((1, 1), (2, 2), (3, 3)):
            session.add(
                _make_reading(
                    session_id=old_ms.id,
                    seq_no=seq_no,
                    recorded_at=datetime(2026, 12, 19, hour, 10, 0),
                    data_source="HARDWARE_BLE",
                    quality_status="VALID",
                )
            )

        # Unrelated second wound with readings must not leak into target wound coverage
        other_wound, _other_dev, other_ms = await _create_wound_fixture(
            session,
            suffix="OTHER",
            started_at=datetime(2026, 12, 19, 0, 30, 0),
        )
        assert other_wound.id != wound.id
        session.add_all(
            [
                _make_reading(
                    session_id=other_ms.id,
                    seq_no=1,
                    recorded_at=datetime(2026, 12, 19, 6, 15, 0),
                    data_source="HARDWARE_WIFI",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=other_ms.id,
                    seq_no=2,
                    recorded_at=datetime(2026, 12, 19, 7, 15, 0),
                    data_source="HARDWARE_WIFI",
                    quality_status="VALID",
                ),
            ]
        )
        await session.commit()

        # Swap patch atomically -> old_ms becomes CLOSED, new_ms becomes ACTIVE
        new_sess_resp = await create_monitoring_session(
            session,
            doctor,
            MonitoringSessionCreateRequest(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=spare_patch.id,
                end_reason="PATCH_CHANGE",
                detail="当日更换贴片",
            ),
        )
        assert old_ms.id in new_sess_resp.closed_session_ids

        # New session records overlapping 03:45 plus 04:00 and 05:00
        for seq_no, ts in (
            (1, datetime(2026, 12, 19, 3, 45, 0)),
            (2, datetime(2026, 12, 19, 4, 15, 0)),
            (3, datetime(2026, 12, 19, 5, 20, 0)),
        ):
            session.add(
                _make_reading(
                    session_id=new_sess_resp.id,
                    seq_no=seq_no,
                    recorded_at=ts,
                    data_source="HARDWARE_BLE",
                    quality_status="VALID",
                )
            )
        await session.commit()

        # 5 distinct hourly buckets {1, 2, 3, 4, 5} -> round(5/24 * 100, 1) == 20.8
        summary_after_swap = await _build_wound_summary(session, wound)
        assert summary_after_swap.active_session is not None
        assert summary_after_swap.today_valid_coverage_pct == 20.8

        # Even when no active session remains (all sessions CLOSED today), coverage is retained
        new_ms = await session.scalar(
            select(MonitoringSession).where(MonitoringSession.id == new_sess_resp.id)
        )
        assert new_ms is not None
        new_ms.status = "CLOSED"
        new_ms.ended_at = fixed_now
        new_ms.end_reason = "HEALED"
        await session.commit()

        summary_no_active = await _build_wound_summary(session, wound)
        assert summary_no_active.active_session is None
        assert summary_no_active.today_valid_coverage_pct == 20.8


async def test_today_coverage_excludes_yesterday_future_invalid_and_suspect(
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yesterday 23:55, future now+1h, INVALID, and SUSPECT readings never count toward today."""
    fixed_now = datetime(2026, 12, 19, 12, 0, 0)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        wound, _device, ms = await _create_wound_fixture(
            session,
            suffix="FILTERS",
            started_at=datetime(2026, 12, 18, 22, 0, 0),
        )
        session.add_all(
            [
                _make_reading(
                    session_id=ms.id,
                    seq_no=1,
                    recorded_at=datetime(2026, 12, 18, 23, 55, 0),
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=ms.id,
                    seq_no=2,
                    recorded_at=fixed_now + timedelta(hours=1),
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=ms.id,
                    seq_no=3,
                    recorded_at=datetime(2026, 12, 19, 8, 15, 0),
                    quality_status="INVALID",
                ),
                _make_reading(
                    session_id=ms.id,
                    seq_no=4,
                    recorded_at=datetime(2026, 12, 19, 9, 15, 0),
                    quality_status="SUSPECT",
                ),
            ]
        )
        await session.commit()

        summary_excluded = await _build_wound_summary(session, wound)
        assert summary_excluded.today_valid_coverage_pct == 0.0

        # Adding 1 today VALID frame moves coverage strictly from 0.0 -> 4.2
        session.add(
            _make_reading(
                session_id=ms.id,
                seq_no=5,
                recorded_at=datetime(2026, 12, 19, 10, 15, 0),
                quality_status="VALID",
            )
        )
        await session.commit()

        summary_with_valid = await _build_wound_summary(session, wound)
        assert summary_with_valid.today_valid_coverage_pct == 4.2


async def test_today_coverage_provenance_isolation_real_vs_pure_sim(
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIMULATOR cannot boost real clinical wound coverage, while pure-SIM demo works normally."""
    fixed_now = datetime(2026, 12, 19, 12, 0, 0)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        # 1. Real wound with real VALID reading today + injected SIMULATOR VALID readings today
        real_wound, _real_dev, real_ms = await _create_wound_fixture(
            session,
            suffix="REAL-TODAY",
            started_at=datetime(2026, 12, 19, 0, 10, 0),
        )
        session.add(
            _make_reading(
                session_id=real_ms.id,
                seq_no=1,
                recorded_at=datetime(2026, 12, 19, 8, 30, 0),
                data_source="HARDWARE_WIFI",
                quality_status="VALID",
            )
        )
        for idx, hour in enumerate((1, 2, 3, 4), start=2):
            session.add(
                _make_reading(
                    session_id=real_ms.id,
                    seq_no=idx,
                    recorded_at=datetime(2026, 12, 19, hour, 30, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                )
            )

        # 2. Real wound whose real telemetry came in a closed session yesterday,
        #    and today's active session only received SIMULATOR VALID injections.
        hist_real_wound, hist_dev, hist_old_ms = await _create_wound_fixture(
            session,
            suffix="REAL-HIST",
            started_at=datetime(2026, 12, 18, 18, 0, 0),
            active=False,
        )
        session.add(
            _make_reading(
                session_id=hist_old_ms.id,
                seq_no=1,
                recorded_at=datetime(2026, 12, 18, 20, 0, 0),
                data_source="MANUAL",
                quality_status="VALID",
            )
        )
        hist_new_patch = Patch(
            patch_sn="PATCH-COV-REAL-HIST-NEW",
            batch_no="B2026-COV",
            patch_model="CHRONIC",
            status="IN_USE",
        )
        session.add(hist_new_patch)
        await session.flush()
        hist_active_ms = MonitoringSession(
            wound_id=hist_real_wound.id,
            device_id=hist_dev.id,
            patch_id=hist_new_patch.id,
            status="ACTIVE",
            started_at=datetime(2026, 12, 19, 1, 0, 0),
        )
        session.add(hist_active_ms)
        await session.flush()
        for idx, hour in enumerate((2, 3, 4), start=1):
            session.add(
                _make_reading(
                    session_id=hist_active_ms.id,
                    seq_no=idx,
                    recorded_at=datetime(2026, 12, 19, hour, 15, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                )
            )

        # 3. Pure simulation demo wound (no real telemetry anywhere)
        sim_wound, _sim_dev, sim_ms = await _create_wound_fixture(
            session,
            suffix="PURE-SIM",
            started_at=datetime(2026, 12, 18, 22, 0, 0),
        )
        session.add_all(
            [
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=1,
                    recorded_at=datetime(2026, 12, 18, 23, 55, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=2,
                    recorded_at=datetime(2026, 12, 19, 1, 10, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=3,
                    recorded_at=datetime(2026, 12, 19, 1, 40, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=4,
                    recorded_at=datetime(2026, 12, 19, 2, 10, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=5,
                    recorded_at=datetime(2026, 12, 19, 3, 10, 0),
                    data_source="SIMULATOR",
                    quality_status="VALID",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=6,
                    recorded_at=datetime(2026, 12, 19, 4, 10, 0),
                    data_source="SIMULATOR",
                    quality_status="SUSPECT",
                ),
                _make_reading(
                    session_id=sim_ms.id,
                    seq_no=7,
                    recorded_at=datetime(2026, 12, 19, 5, 10, 0),
                    data_source="SIMULATOR",
                    quality_status="INVALID",
                ),
            ]
        )
        await session.commit()

        assert (await _build_wound_summary(session, real_wound)).today_valid_coverage_pct == 4.2
        assert (
            await _build_wound_summary(session, hist_real_wound)
        ).today_valid_coverage_pct == 0.0
        assert (await _build_wound_summary(session, sim_wound)).today_valid_coverage_pct == 12.5


async def test_today_coverage_zero_and_full_24_buckets_end_to_end(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covering 0 buckets yields 0.0 and covering all 24 hours across sessions yields 100.0."""
    fixed_now = datetime(2026, 12, 19, 23, 59, 59)
    monkeypatch.setattr(clinical_service, "now_mysql_naive", lambda: fixed_now)

    async with db_manager.sessionmaker() as session:
        doctor = await _create_doctor_token(session, suffix="full")
        wound, device, old_ms = await _create_wound_fixture(
            session,
            suffix="FULL",
            started_at=datetime(2026, 12, 19, 0, 0, 0),
        )
        # Empty wound -> 0.0
        assert (await _build_wound_summary(session, wound)).today_valid_coverage_pct == 0.0

        # Populate hours 0..11 in old session, swap patch, populate hours 12..23 in new session
        for hour in range(12):
            session.add(
                _make_reading(
                    session_id=old_ms.id,
                    seq_no=hour + 1,
                    recorded_at=datetime(2026, 12, 19, hour, 5, 0),
                    data_source="HARDWARE_WIFI",
                    quality_status="VALID",
                )
            )
        new_patch = Patch(
            patch_sn="PATCH-COV-FULL-NEW",
            batch_no="B2026-COV",
            patch_model="CHRONIC",
            status="UNUSED",
        )
        session.add(new_patch)
        await session.flush()

        new_sess_resp = await create_monitoring_session(
            session,
            doctor,
            MonitoringSessionCreateRequest(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=new_patch.id,
                end_reason="PATCH_CHANGE",
            ),
        )
        for hour in range(12, 24):
            session.add(
                _make_reading(
                    session_id=new_sess_resp.id,
                    seq_no=hour + 1,
                    recorded_at=datetime(2026, 12, 19, hour, 5, 0),
                    data_source="HARDWARE_WIFI",
                    quality_status="VALID",
                )
            )
        await session.commit()

        assert (await _build_wound_summary(session, wound)).today_valid_coverage_pct == 100.0

    app = create_app(settings=test_settings, db=db_manager)
    token = create_access_token(doctor, test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/patients", headers=headers)
        assert resp.status_code == 200
        assert resp.json()[0]["wounds"][0]["today_valid_coverage_pct"] == 100.0
