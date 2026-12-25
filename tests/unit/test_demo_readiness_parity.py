"""Parity and lifecycle-path tests for the fast demo readiness projection."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import (
    KineticsAssessment,
    MonitoringSession,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.services import demo_lifecycle_service as demo
from app.services import demo_readiness as readiness_module
from app.services.ai import healing_service, trend_service
from app.services.demo_readiness import readiness_for_wound_fast
from app.services.seed_service import seed_demo_data_if_empty


async def _compare_all(db: DatabaseManager, settings: Settings) -> None:
    async with db.sessionmaker() as session:
        wounds = list((await session.scalars(select(Wound).order_by(Wound.id))).all())
    assert len(wounds) == 4
    for wound in wounds:
        full = await demo._readiness_for_wound(db, wound.id, wound.wound_type, settings)
        fast = await readiness_for_wound_fast(db, wound.id, wound.wound_type, settings)
        assert fast.model_dump() == full.model_dump(), wound.wound_code


async def _active_session(db: DatabaseManager, wound_id: int) -> MonitoringSession:
    async with db.sessionmaker() as session:
        row = await session.scalar(
            select(MonitoringSession)
            .where(
                MonitoringSession.wound_id == wound_id,
                MonitoringSession.status == "ACTIVE",
            )
            .order_by(MonitoringSession.id.desc())
            .limit(1)
        )
        assert row is not None
        return row


def _reading(
    session: MonitoringSession,
    *,
    seq_no: int,
    recorded_at: Any,
    data_source: str,
    quality_status: str = "VALID",
) -> SensorReading:
    return SensorReading(
        session_id=session.id,
        seq_epoch=0,
        seq_no=seq_no,
        recorded_at=recorded_at,
        ph_value=8.35,
        ros_umol=360.0,
        glucose_mmol=16.8,
        temp_c=38.2,
        humidity_pct=84.0,
        conductivity_ms=13.5,
        data_source=data_source,
        calibration_version="cal-mxene-v1.0",
        quality_status=quality_status,
    )


async def test_fast_readiness_matches_full_analyzer_across_demo_edge_cases(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    fixed_now = now_mysql_naive().replace(microsecond=0)
    for module in (demo, readiness_module, trend_service, healing_service):
        monkeypatch.setattr(module, "now_mysql_naive", lambda: fixed_now)

    # Normal seeded data: READY + PARTIAL combinations and literature evidence.
    await _compare_all(db_manager, test_settings)

    wound1 = (await _active_session(db_manager, 1)).wound_id
    wound1_session = await _active_session(db_manager, wound1)
    async with db_manager.sessionmaker() as session:
        # Adding a real clinician measurement switches the measurement context.
        session.add(
            WoundMeasurement(
                wound_id=wound1,
                measured_at=fixed_now - timedelta(hours=2),
                area_cm2=5.2,
                depth_mm=1.2,
                exudate_level="LOW",
                granulation_pct=76.0,
                stage_label="PROLIFERATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=1,
                notes="手工复核测量",
            )
        )
        # A real reading older than the 48h chart window still forces CLINICAL
        # provenance in the full trend analyzer, which the fast path must mirror.
        session.add(
            _reading(
                wound1_session,
                seq_no=51001,
                recorded_at=fixed_now - timedelta(hours=72),
                data_source="HARDWARE_WIFI",
            )
        )
        await session.commit()
    await _compare_all(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        session.add(
            _reading(
                wound1_session,
                seq_no=51002,
                recorded_at=fixed_now - timedelta(hours=1),
                data_source="HARDWARE_WIFI",
                quality_status="SUSPECT",
            )
        )
        await session.commit()
    await _compare_all(db_manager, test_settings)

    # No current kinetics: latest release fields must be unavailable.
    wound2_session = await _active_session(db_manager, 2)
    async with db_manager.sessionmaker() as session:
        await session.execute(
            delete(KineticsAssessment).where(KineticsAssessment.session_id == wound2_session.id)
        )
        await session.commit()
    await _compare_all(db_manager, test_settings)

    # Only INVALID/SUSPECT telemetry: validity and freshness gates must agree.
    wound3_session = await _active_session(db_manager, 3)
    async with db_manager.sessionmaker() as session:
        rows = list(
            (
                await session.scalars(
                    select(SensorReading).where(SensorReading.session_id == wound3_session.id)
                )
            ).all()
        )
        for row in rows:
            row.quality_status = "INVALID"
        session.add(
            _reading(
                wound3_session,
                seq_no=52001,
                recorded_at=fixed_now - timedelta(hours=1),
                data_source="SIMULATOR",
                quality_status="SUSPECT",
            )
        )
        await session.commit()
    await _compare_all(db_manager, test_settings)


async def test_internal_lifecycle_paths_skip_readiness_and_public_overview_uses_fast_path(
    db_manager: DatabaseManager,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    calls = 0

    async def counted_fast(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return await readiness_for_wound_fast(*args, **kwargs)

    async def legacy_full_must_not_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("public overview should use the fast readiness path")

    monkeypatch.setattr(demo, "readiness_for_wound_fast", counted_fast)
    monkeypatch.setattr(demo, "_readiness_for_wound", legacy_full_must_not_run)

    public = await demo.overview(db_manager, settings=test_settings)
    assert [item.ai_readiness.status for item in public.items] == [
        "READY",
        "PARTIAL",
        "PARTIAL",
        "READY",
    ]
    assert calls == len(public.items)

    calls = 0
    internal = await demo.overview(db_manager, settings=test_settings, include_readiness=False)
    assert calls == 0
    assert all(item.ai_readiness is None for item in internal.items)

    targets = await demo._targets(db_manager, public.items[0].wound_id)
    assert calls == 0
    assert targets[0].wound_id == public.items[0].wound_id

    captured: dict[str, Any] = {}

    async def fake_overview(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(items=[])

    monkeypatch.setattr(demo, "overview", fake_overview)
    await demo.check_and_rotate_expired_demo_sessions(
        db_manager, SimpleNamespace(), now=fixed_now()
    )
    assert captured.get("include_readiness") is False


def fixed_now() -> Any:
    return now_mysql_naive()
