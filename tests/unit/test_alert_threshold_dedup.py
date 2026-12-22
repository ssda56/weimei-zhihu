"""Threshold alert episode dedup across readings, acknowledgement, resolution and sessions."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import Alert, MonitoringSession, SensorReading
from app.models.base import now_mysql_naive
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.consumers.alert_engine import evaluate_alerts

_NORMAL = {
    "ph_value": 6.8,
    "ros_umol": 30.0,
    "glucose_mmol": 6.0,
    "temp_c": 36.5,
    "humidity_pct": 60.0,
    "conductivity_ms": 6.0,
}


async def _clean_session_ids(db_manager: DatabaseManager, test_settings: Settings) -> list[int]:
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as session:
        has_alerts = select(Alert.id).where(Alert.session_id == MonitoringSession.id).exists()
        rows = await session.scalars(
            select(MonitoringSession.id).where(~has_alerts).order_by(MonitoringSession.id.asc())
        )
        return list(rows.all())


async def _add_reading(
    session: AsyncSession,
    monitoring_session: MonitoringSession,
    *,
    seq_no: int,
    recorded_at: datetime,
    data_source: str = "HARDWARE_WIFI",
    **overrides: float,
) -> SensorReading:
    values = {**_NORMAL, **overrides}
    reading = SensorReading(
        session_id=monitoring_session.id,
        seq_no=9000 + seq_no,
        recorded_at=recorded_at,
        data_source=data_source,
        **values,
    )
    session.add(reading)
    await session.flush()
    return reading


async def _evaluate(
    session: AsyncSession,
    monitoring_session: MonitoringSession,
    *,
    seq_no: int,
    recorded_at: datetime,
    data_source: str = "HARDWARE_WIFI",
    **overrides: float,
) -> tuple[list[Alert], SensorReading]:
    reading = await _add_reading(
        session,
        monitoring_session,
        seq_no=seq_no,
        recorded_at=recorded_at,
        data_source=data_source,
        **overrides,
    )
    alerts = await evaluate_alerts(session, reading, monitoring_session)
    await session.commit()
    return alerts, reading


async def test_same_severity_critical_repeats_are_suppressed_beyond_cooldown(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        first, first_reading = await _evaluate(
            session,
            monitoring,
            seq_no=1,
            recorded_at=now - timedelta(minutes=45),
            glucose_mmol=17.29,
        )
        assert [(alert.metric_name, alert.severity) for alert in first] == [("glucose", "CRITICAL")]
        alert_id = first[0].id

        # The screenshot repeats at 8 minutes and 39 minutes, both far beyond the old 60s window.
        second, _ = await _evaluate(
            session,
            monitoring,
            seq_no=2,
            recorded_at=now - timedelta(minutes=8),
            glucose_mmol=17.20,
        )
        third, _ = await _evaluate(
            session,
            monitoring,
            seq_no=3,
            recorded_at=now,
            glucose_mmol=17.10,
        )
        assert second == [] and third == []
        rows = list(
            (await session.scalars(select(Alert).where(Alert.session_id == monitoring.id))).all()
        )
        assert len(rows) == 1
        assert rows[0].id == alert_id and rows[0].reading_id == first_reading.id
        assert rows[0].status == "OPEN" and "17.29" in rows[0].metric_value


async def test_acknowledged_but_unresolved_alert_still_suppresses_repeats(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        first, _ = await _evaluate(
            session, monitoring, seq_no=1, recorded_at=now, glucose_mmol=17.29
        )
        alert = first[0]
        alert.status = "ACKNOWLEDGED"
        alert.acknowledged_by_name = "林舒言 副主任医师"
        alert.acknowledged_at = now
        await session.commit()

        repeat, _ = await _evaluate(
            session,
            monitoring,
            seq_no=2,
            recorded_at=now + timedelta(minutes=10),
            glucose_mmol=17.20,
        )
        assert repeat == []
        assert (
            await session.scalar(
                select(func.count(Alert.id)).where(Alert.session_id == monitoring.id)
            )
            == 1
        )
        assert alert.status == "ACKNOWLEDGED"


async def test_only_severity_escalation_creates_new_alert_and_deescalation_is_silent(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        warning, _ = await _evaluate(
            session, monitoring, seq_no=1, recorded_at=now, glucose_mmol=12.0
        )
        assert [(alert.metric_name, alert.severity) for alert in warning] == [
            ("glucose", "WARNING")
        ]
        critical, _ = await _evaluate(
            session, monitoring, seq_no=2, recorded_at=now + timedelta(minutes=1), glucose_mmol=17.5
        )
        assert [(alert.metric_name, alert.severity) for alert in critical] == [
            ("glucose", "CRITICAL")
        ]
        repeat, _ = await _evaluate(
            session, monitoring, seq_no=3, recorded_at=now + timedelta(minutes=2), glucose_mmol=18.0
        )
        deescalated, _ = await _evaluate(
            session, monitoring, seq_no=4, recorded_at=now + timedelta(minutes=3), glucose_mmol=12.5
        )
        assert repeat == [] and deescalated == []

        # Even after the critical alert is resolved, the older unresolved warning remains the guard.
        critical[0].status = "RESOLVED"
        critical[0].resolved_at = now + timedelta(minutes=3)
        await session.commit()
        still_guarded, _ = await _evaluate(
            session, monitoring, seq_no=5, recorded_at=now + timedelta(minutes=4), glucose_mmol=12.0
        )
        assert still_guarded == []
        rows = list(
            (await session.scalars(select(Alert).where(Alert.session_id == monitoring.id))).all()
        )
        assert [(row.metric_name, row.severity) for row in rows] == [
            ("glucose", "WARNING"),
            ("glucose", "CRITICAL"),
        ]


async def test_opposite_directions_on_two_sided_metric_are_distinct_episodes(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        low, _ = await _evaluate(session, monitoring, seq_no=1, recorded_at=now, ph_value=5.4)
        assert [(item.metric_name, item.severity) for item in low] == [("ph", "CRITICAL")]
        assert low[0].threshold_desc.startswith("≤")

        high, _ = await _evaluate(
            session,
            monitoring,
            seq_no=2,
            recorded_at=now + timedelta(minutes=1),
            ph_value=8.2,
        )
        assert [(item.metric_name, item.severity) for item in high] == [("ph", "CRITICAL")]
        assert high[0].threshold_desc.startswith("≥")

        repeat_low, _ = await _evaluate(
            session,
            monitoring,
            seq_no=3,
            recorded_at=now + timedelta(minutes=2),
            ph_value=5.35,
        )
        repeat_high, _ = await _evaluate(
            session,
            monitoring,
            seq_no=4,
            recorded_at=now + timedelta(minutes=3),
            ph_value=8.3,
        )
        assert repeat_low == [] and repeat_high == []
        rows = list(
            (await session.scalars(select(Alert).where(Alert.session_id == monitoring.id))).all()
        )
        assert len(rows) == 2
        assert {row.threshold_desc[0] for row in rows} == {"≤", "≥"}


async def test_different_breaching_metrics_remain_independent(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        first, _ = await _evaluate(
            session, monitoring, seq_no=1, recorded_at=now, glucose_mmol=17.29
        )
        assert [(alert.metric_name, alert.severity) for alert in first] == [("glucose", "CRITICAL")]
        second, _ = await _evaluate(
            session,
            monitoring,
            seq_no=2,
            recorded_at=now + timedelta(minutes=5),
            glucose_mmol=17.20,
            ph_value=8.1,
            ros_umol=200.0,
        )
        assert [(alert.metric_name, alert.severity) for alert in second] == [
            ("ph", "CRITICAL"),
            ("ros", "WARNING"),
        ]
        third, _ = await _evaluate(
            session,
            monitoring,
            seq_no=3,
            recorded_at=now + timedelta(minutes=10),
            glucose_mmol=17.1,
            ph_value=8.2,
            ros_umol=220.0,
        )
        assert third == []
        assert (
            await session.scalar(
                select(func.count(Alert.id)).where(Alert.session_id == monitoring.id)
            )
            == 3
        )


async def test_resolved_alert_cools_down_then_allows_a_new_episode(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        monitoring = await session.get(MonitoringSession, session_ids[0])
        assert monitoring is not None
        first, _ = await _evaluate(
            session, monitoring, seq_no=1, recorded_at=now, glucose_mmol=17.0
        )
        alert = first[0]
        alert.status = "RESOLVED"
        alert.resolved_at = now_mysql_naive()
        await session.commit()

        cooled, _ = await _evaluate(
            session, monitoring, seq_no=2, recorded_at=now, glucose_mmol=17.2
        )
        assert cooled == []

        alert.resolved_at = now_mysql_naive() - timedelta(seconds=61)
        await session.commit()
        next_episode, _ = await _evaluate(
            session,
            monitoring,
            seq_no=3,
            recorded_at=now + timedelta(minutes=2),
            glucose_mmol=17.3,
        )
        assert [(item.metric_name, item.severity) for item in next_episode] == [
            ("glucose", "CRITICAL")
        ]
        assert (
            await session.scalar(
                select(func.count(Alert.id)).where(Alert.session_id == monitoring.id)
            )
            == 2
        )


async def test_episode_scope_is_wound_and_source_stream_across_session_rotation(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    session_ids = await _clean_session_ids(db_manager, test_settings)
    now = now_mysql_naive().replace(microsecond=0)
    async with db_manager.sessionmaker() as session:
        session_a = await session.get(MonitoringSession, session_ids[0])
        assert session_a is not None
        session_b = None
        for session_id in session_ids[1:]:
            candidate = await session.get(MonitoringSession, session_id)
            if candidate is not None and candidate.wound_id != session_a.wound_id:
                session_b = candidate
                break
        assert session_b is not None

        clinical_a, _ = await _evaluate(
            session, session_a, seq_no=1, recorded_at=now, glucose_mmol=17.0
        )
        clinical_b, _ = await _evaluate(
            session, session_b, seq_no=1, recorded_at=now, glucose_mmol=17.0
        )
        simulated_a, _ = await _evaluate(
            session,
            session_a,
            seq_no=2,
            recorded_at=now + timedelta(minutes=1),
            data_source="SIMULATOR",
            glucose_mmol=17.1,
        )
        assert len(clinical_a) == 1 and len(clinical_b) == 1 and len(simulated_a) == 1

        # Rotate wound A's session: the same unresolved clinical episode stays deduplicated.
        session_a.status = "CLOSED"
        session_a.ended_at = now + timedelta(minutes=2)
        session_a.end_reason = "PATCH_CHANGE"
        await session.flush()
        session_a2 = MonitoringSession(
            wound_id=session_a.wound_id,
            device_id=session_a.device_id,
            patch_id=session_a.patch_id,
            status="ACTIVE",
            started_at=now + timedelta(minutes=2),
            is_simulated=session_a.is_simulated,
        )
        session.add(session_a2)
        await session.flush()
        rotated, _ = await _evaluate(
            session,
            session_a2,
            seq_no=1,
            recorded_at=now + timedelta(minutes=3),
            glucose_mmol=17.2,
        )
        assert rotated == []

        wound_alerts = list(
            (
                await session.scalars(
                    select(Alert.severity)
                    .join(MonitoringSession, Alert.session_id == MonitoringSession.id)
                    .join(SensorReading, Alert.reading_id == SensorReading.id)
                    .where(
                        MonitoringSession.wound_id == session_a.wound_id,
                        Alert.metric_name == "glucose",
                    )
                )
            ).all()
        )
        assert wound_alerts == ["CRITICAL", "CRITICAL"]
        assert (
            await session.scalar(
                select(func.count(Alert.id))
                .join(SensorReading, Alert.reading_id == SensorReading.id)
                .where(
                    SensorReading.session_id == session_a.id,
                    SensorReading.source_stream == "CLINICAL",
                )
            )
            == 1
        )
