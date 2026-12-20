"""Simulated-only patch clock and recovery. Clinical observation times never move."""

import asyncio
from datetime import datetime, timedelta
from weakref import WeakValueDictionary

from fastapi import HTTPException
from sqlalchemy import false, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.core.logging import get_logger
from app.core.security import TokenPayload
from app.models import CareEvent, Device, Patch, Patient, Wound
from app.models import DemoPatchPolicy as Policy
from app.models import DemoRuntimeConfig as Config
from app.models import MonitoringSession as MS
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest, MonitoringSessionResponse
from app.schemas.demo import DemoItem, DemoLifecycleOverviewResponse
from app.schemas.telemetry import SimulatorInjectRequest
from app.services.clinical_service import (
    DEMO_SWITCH,
    RotationSkipped,
    compute_patch_lifecycle,
    create_monitoring_session,
)
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
from app.services.telemetry.pipeline import TelemetryPipeline

logger = get_logger(__name__)
PRESETS = {
    "PT-2026-101": ("DIABETIC_FOOT", 48, "HYPERGLYCEMIA_STRESS"),
    "PT-2026-102": ("POST_OP_SSI", 66, "PATCH_THERAPY_RESPONSE"),
    "PT-2026-103": ("PRESSURE_ULCER", 14, "NORMAL_HEALING"),
    "PT-2026-104": ("DRUG_RESISTANT", 32, "NORMAL_HEALING"),
}
# SQLite in-memory sessions share a connection. SQL locks and expected ids
# remain authoritative across workers.
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def _lock(key: int) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


_context = (
    select(Wound, Device, MS, Patch, Patient)
    .select_from(Wound)
    .join(MS, MS.wound_id == Wound.id)
    .join(Device, Device.id == MS.device_id)
    .join(Patch, Patch.id == MS.patch_id)
    .join(Patient, Patient.id == Wound.patient_id)
    .where(
        MS.status == "ACTIVE",
        MS.is_simulated.is_(True),
        Patient.is_simulated.is_(True),
        Device.is_simulated.is_(True),
        Patch.is_simulated.is_(True),
        Patch.status == "IN_USE",
    )
)
_managed = (
    _context.add_columns(Policy)
    .join(Policy, Policy.wound_id == Wound.id)
    .where(Policy.patient_id == Patient.id)
)


async def ensure_demo_policies_initialized(session: AsyncSession) -> None:
    pending: list[Config | Policy] = []
    if not await session.get(Config, DEMO_SWITCH):
        pending.append(Config(config_key=DEMO_SWITCH, config_value="true"))
    rows = await session.execute(
        _context.where(
            Patient.patient_code.in_(PRESETS),
            ~select(Policy.id).where(Policy.wound_id == Wound.id).exists(),
        )
    )
    for wound, device, _ms, _patch, patient in rows:
        kind, hours, scenario = PRESETS[patient.patient_code]
        if (
            wound.wound_type == kind
            and device.device_uid == "ESP32-WM-" + patient.patient_code[-3:]
        ):
            pending.append(
                Policy(
                    patient_id=patient.id,
                    wound_id=wound.id,
                    preset_key=patient.patient_code,
                    default_used_hours=hours,
                    default_scenario=scenario,
                    demo_time_offset_seconds=(hours - 48) * 3600,
                )
            )
    for row in pending:
        try:
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError:
            # Only a concurrent insert of this key is benign.
            key = (
                select(Policy.id).where(Policy.wound_id == row.wound_id)
                if isinstance(row, Policy)
                else select(Config.config_key).where(Config.config_key == DEMO_SWITCH)
            )
            if await session.scalar(key.with_for_update()) is None:
                raise


async def overview(
    db: DatabaseManager, now: datetime | None = None
) -> DemoLifecycleOverviewResponse:
    now = now or now_mysql_naive()
    async with db.sessionmaker() as session:
        config = await session.get(Config, DEMO_SWITCH)
        enabled = bool(config and config.config_value == "true")
        items = []
        for w, d, m, h, p, policy in await session.execute(_managed.order_by(Patient.patient_code)):
            life = compute_patch_lifecycle(
                m.started_at,
                h.shelf_life_hours,
                now,
                is_simulated=True,
                demo_time_offset_seconds=policy.demo_time_offset_seconds,
            )
            running = enabled and policy.auto_rotate_enabled and not policy.hold_expired
            items.append(
                DemoItem(
                    patient_id=p.id,
                    patient_code=p.patient_code,
                    patient_name=p.name,
                    wound_id=w.id,
                    wound_code=w.wound_code,
                    wound_type=w.wound_type,
                    device_id=d.id,
                    device_uid=d.device_uid,
                    session_id=m.id,
                    started_at=m.started_at,
                    patch_id=h.id,
                    patch_sn=h.patch_sn,
                    shelf_life_hours=h.shelf_life_hours,
                    effective_used_seconds=life.effective_used_seconds,
                    remaining_seconds=life.remaining_seconds,
                    lifecycle_status=life.patch_lifecycle_status,
                    auto_rotate_enabled=policy.auto_rotate_enabled,
                    hold_expired=policy.hold_expired,
                    next_auto_rotate_at=now + timedelta(seconds=life.remaining_seconds)
                    if running
                    else None,
                    rotation_count=policy.rotation_count,
                    last_rotated_at=policy.last_rotated_at,
                    default_used_hours=policy.default_used_hours,
                    default_scenario=policy.default_scenario,
                )
            )
    return DemoLifecycleOverviewResponse(
        global_auto_rotate_enabled=enabled, server_time=now, items=items
    )


async def notify_session(
    session: AsyncSession, pipeline: TelemetryPipeline, resp: MonitoringSessionResponse
) -> None:
    if resp.closed_session_ids:
        pipeline.reset_closed_sessions(resp.closed_session_ids)
    try:
        patient_id = await session.scalar(select(Wound.patient_id).where(Wound.id == resp.wound_id))
        event = (
            await session.get(CareEvent, resp.patch_change_event_id)
            if resp.patch_change_event_id
            else None
        )
        payload = {
            "session": resp.model_dump(mode="json"),
            "patch": {"id": resp.patch_id, "patch_sn": resp.patch_sn, "status": "IN_USE"},
            "care_event": {
                "id": event.id,
                "title": event.title,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at.isoformat(),
                "detail": event.detail,
            }
            if event
            else None,
        }
        await session.commit()
        if patient_id:
            await pipeline.broker.broadcast_event(
                event_type="session_updated",
                patient_id=patient_id,
                wound_id=resp.wound_id,
                payload=payload,
            )
    except Exception as exc:
        logger.warning("session_notification_failed", exc_type=type(exc).__name__)


async def _rotate(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    item: DemoItem,
    *,
    doctor: TokenPayload | None = None,
    now: datetime | None = None,
    simulator: SimulatorAdapter | None = None,
) -> None:
    title = "演示重置换片" if simulator else "演示手动模拟换片" if doctor else "模拟自动换片"
    async with _lock(item.wound_id), db.sessionmaker() as session:
        try:
            response = await create_monitoring_session(
                session,
                doctor,
                MonitoringSessionCreateRequest(
                    wound_id=item.wound_id, device_id=item.device_id, patch_id=item.patch_id
                ),
                expected_active_session_id=item.session_id,
                auto_create_sim_patch=True,
                event_title=title,
                check_expiry=doctor is None,
                reset_preset=simulator is not None,
                now=now,
            )
        except RotationSkipped:
            return
        await notify_session(session, pipeline, response)
        if simulator:
            request = SimulatorInjectRequest.model_validate(
                {"wound_id": item.wound_id, "scenario": item.default_scenario}
            )
            await simulator.inject_once(
                session, request, add_jitter=False, expected_session_id=response.id
            )


async def check_and_rotate_expired_demo_sessions(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    *,
    now: datetime | None = None,
    wound_id: int | None = None,
) -> None:
    async with db.sessionmaker() as session:
        switch = await session.get(Config, DEMO_SWITCH)
        if not switch or switch.config_value != "true":
            return
    for item in (await overview(db, now)).items:
        if wound_id is not None and item.wound_id != wound_id:
            continue
        if item.auto_rotate_enabled and not item.hold_expired and item.remaining_seconds == 0:
            try:
                await _rotate(db, pipeline, item, now=now)
            except Exception as exc:
                logger.warning(
                    "demo_rotation_failed", wound_id=item.wound_id, exc_type=type(exc).__name__
                )


async def _targets(db: DatabaseManager, wound_id: int | None) -> list[DemoItem]:
    items = (await overview(db)).items
    if wound_id is None:
        return [i for i in items if i.patient_code in PRESETS]
    for item in items:
        if item.wound_id == wound_id:
            return [item]
    raise HTTPException(404, "未找到模拟监测会话")


async def rotate_demo_patch_now(
    db: DatabaseManager, pipeline: TelemetryPipeline, wound_id: int, doctor: TokenPayload
) -> None:
    await _rotate(db, pipeline, (await _targets(db, wound_id))[0], doctor=doctor)


async def reset_demo_scenario(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    doctor: TokenPayload,
    *,
    wound_id: int | None = None,
) -> None:
    for item in await _targets(db, wound_id):
        await _rotate(db, pipeline, item, doctor=doctor, simulator=simulator)


async def _set_policy(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    wound_id: int,
    *,
    used_hours: float | None = None,
    hold_expired: bool | None = None,
    enabled: bool | None = None,
) -> None:
    async with _lock(wound_id), db.sessionmaker() as session:
        if session.get_bind().dialect.name == "sqlite":
            await session.execute(update(Wound).where(false()).values(id=Wound.id))
        else:
            await session.scalar(select(Wound.id).where(Wound.id == wound_id).with_for_update())
        row = (
            await session.execute(_managed.where(Wound.id == wound_id).with_for_update())
        ).one_or_none()
        if not row:
            raise HTTPException(404, "未找到模拟监测会话")
        w, d, m, h, p, policy = row
        now = now_mysql_naive()
        if enabled is not None:
            policy.auto_rotate_enabled = enabled
        if used_hours is not None:
            elapsed = max(0, (now - m.started_at).total_seconds())
            policy.demo_time_offset_seconds = round(used_hours * 3600 - elapsed)
            policy.hold_expired = used_hours >= 72 if hold_expired is None else hold_expired
        life = compute_patch_lifecycle(
            m.started_at,
            h.shelf_life_hours,
            now,
            is_simulated=True,
            demo_time_offset_seconds=policy.demo_time_offset_seconds,
        )
        resp = MonitoringSessionResponse(
            id=m.id,
            wound_id=w.id,
            device_id=d.id,
            device_uid=d.device_uid,
            patch_id=h.id,
            patch_sn=h.patch_sn,
            status=m.status,
            started_at=m.started_at,
            cumulative_lacs_release_pct=m.cumulative_lacs_release_pct,
            is_simulated=True,
            shelf_life_hours=h.shelf_life_hours,
            server_time=now,
            **life.model_dump(),
        )
        await session.commit()
        await notify_session(session, pipeline, resp)


async def set_demo_patch_progress(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    wound_id: int,
    used_hours: float,
    *,
    hold_expired: bool | None = None,
) -> None:
    if not 0 <= used_hours <= 72:
        raise HTTPException(422, "使用时间应在 0 至 72 小时之间")
    await _set_policy(db, pipeline, wound_id, used_hours=used_hours, hold_expired=hold_expired)


async def set_rotation(
    db: DatabaseManager, pipeline: TelemetryPipeline, enabled: bool, wound_id: int | None = None
) -> None:
    if wound_id is None:
        async with db.sessionmaker() as session:
            await session.execute(
                update(Config)
                .where(Config.config_key == DEMO_SWITCH)
                .values(config_value=str(enabled).lower())
            )
            await session.commit()
    else:
        await _set_policy(db, pipeline, wound_id, enabled=enabled)
    if enabled:
        await check_and_rotate_expired_demo_sessions(db, pipeline, wound_id=wound_id)


class DemoLifecycleMonitor:
    def __init__(self, db: DatabaseManager, pipeline: TelemetryPipeline, interval: float):
        self.db = db
        self.pipeline = pipeline
        self.interval = interval
        self.task: asyncio.Task[None] | None = None

    async def check(self) -> None:
        try:
            await check_and_rotate_expired_demo_sessions(self.db, self.pipeline)
        except Exception as exc:
            logger.warning("demo_scan_failed", exc_type=type(exc).__name__)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            await self.check()

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
