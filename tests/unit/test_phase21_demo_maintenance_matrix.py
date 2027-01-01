"""Phase 21 demo telemetry maintenance, one-click init, L4 task matrix and AI fallback."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select, update

from app.api.deps import get_current_user
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import (
    CareEvent,
    Device,
    KineticsAssessment,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models import DemoPatchPolicy as Policy
from app.models import MonitoringSession as MS
from app.models.base import now_mysql_naive
from app.schemas.common import VerificationStatus
from app.services import demo_lifecycle_service as demo
from app.services.ai import orchestrator as orch
from app.services.ai import sufficiency as sufficiency
from app.services.ai.intent_router import IntentPlan
from app.services.ai.schemas import DraftClaim, MetricReference, StructuredClinicalDraft
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters import sim_adapter as sim_adapter_module
from app.services.telemetry.parser import conductivity_to_humidity

ROOT = "/api/v1/demo/patch-lifecycle"
QUESTIONS = [
    "评估近 24h 感染风险趋势与关键微环境拐点",
    "预测创面愈合周期与 4% LACS 释药状态",
    "解释换贴片及干预后 ROS 变化的时间关联",
    "生成完整结构化 AI 临床诊断报告",
]


@pytest.fixture
async def p21(db_manager, test_settings):
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(test_settings, db_manager)
    async with db_manager.sessionmaker() as session:
        user = await session.scalar(select(User).where(User.role == "DOCTOR"))
        doctor = TokenPayload(user.id, user.username, user.full_name, UserRole.DOCTOR, None)
    app.dependency_overrides[get_current_user] = lambda: doctor
    app.state.telemetry_pipeline.broker.broadcast_event = AsyncMock(return_value=1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield SimpleNamespace(
            client=client,
            app=app,
            db=db_manager,
            settings=test_settings,
            doctor=doctor,
            pipeline=app.state.telemetry_pipeline,
            simulator=app.state.simulator_adapter,
        )
    await app.state.simulator_adapter.shutdown_all()


async def _initialize(ctx, payload=None):
    response = await ctx.client.post(ROOT + "/initialize-demo", json=payload or {})
    assert response.status_code == 200, response.text
    return response.json()


def _by_wound(body):
    return {item["wound_id"]: item for item in body["items"]}


async def _count(db, model, *conditions):
    async with db.sessionmaker() as session:
        return int(
            await session.scalar(select(func.count()).select_from(model).where(*conditions)) or 0
        )


async def _snapshot(db):
    models = (WoundMeasurement, SensorReading, KineticsAssessment, CareEvent)
    async with db.sessionmaker() as session:
        return {
            model.__name__: await session.scalar(select(func.count()).select_from(model))
            for model in models
        }


async def test_phase21_standard_initialize_ready_idempotent_and_simulator_marked(p21):
    async with p21.db.sessionmaker() as session:
        first_wound = await session.scalar(select(Wound).order_by(Wound.id).limit(1))
        assert first_wound is not None
        manual = WoundMeasurement(
            wound_id=first_wound.id,
            measured_at=now_mysql_naive() - timedelta(hours=5),
            area_cm2=first_wound.initial_area_cm2,
            depth_mm=2.0,
            exudate_level="LOW",
            granulation_pct=50.0,
            stage_label=first_wound.current_stage,
            data_source="CLINICIAN_ENTRY",
            recorded_by_user_id=p21.doctor.user_id,
            notes="手工临床记录-必须保留",
        )
        session.add(manual)
        await session.commit()
        manual_id = manual.id
    body = await _initialize(p21)
    assert body["global_auto_telemetry_enabled"] is True
    assert body["telemetry_interval_minutes"] == 30
    assert body["monitor_running"] is False
    assert body["monitor_last_error"] is None
    assert len(body["items"]) == 4

    async with p21.db.sessionmaker() as session:
        for item in body["items"]:
            readiness = item["ai_readiness"]
            assert readiness["status"] == "READY"
            assert readiness["label"] == "已就绪"
            assert set(readiness["supported_tasks"]) == set(sufficiency.TASK_LABELS.values())
            assert readiness["limited_tasks"] == []
            assert readiness["recent_24h_valid_count"] >= 6
            assert readiness["required_24h_valid_count"] == 3
            assert readiness["measurement_count"] >= 4
            assert readiness["required_measurement_count"] == 2
            assert readiness["measurement_span_hours"] >= 24
            assert readiness["required_measurement_span_hours"] == 24.0
            assert readiness["kinetics_available"] is True
            assert readiness["forecast_eligible"] is True
            assert readiness["forecast_status"] == "ELIGIBLE"
            assert readiness["latest_valid_reading_at"] is not None
            assert item["demo_scenario_mode"] == "STANDARD"
            assert item["auto_telemetry_enabled"] is True
            assert item["last_sampled_at"] is not None
            assert item["last_sample_error"] is None
            assert item["high_freq_streaming"] is False

            measurements = list(
                await session.scalars(
                    select(WoundMeasurement).where(WoundMeasurement.wound_id == item["wound_id"])
                )
            )
            sims = [
                m
                for m in measurements
                if m.data_source == "SIMULATOR" and m.notes.startswith(demo.INIT_NOTES_PREFIX)
            ]
            assert len(sims) == 4
            if item["wound_id"] == first_wound.id:
                preserved = [m for m in measurements if m.id == manual_id]
                assert len(preserved) == 1
                assert preserved[0].data_source == "CLINICIAN_ENTRY"
            assert all(m.data_source == "SIMULATOR" for m in measurements if m.id != manual_id), (
                "all seeded simulated follow-up records must be SIMULATOR, not clinician entry"
            )
            assert all(m.recorded_by_user_id == p21.doctor.user_id for m in sims)
            assert (
                max(m.measured_at for m in sims) - min(m.measured_at for m in sims)
            ) >= timedelta(hours=72)

            session_ids = list(
                await session.scalars(select(MS.id).where(MS.wound_id == item["wound_id"]))
            )
            readings = list(
                await session.scalars(
                    select(SensorReading).where(SensorReading.session_id.in_(session_ids))
                )
            )
            assert readings
            assert {r.data_source for r in readings} == {"SIMULATOR"}
            assert {r.source_stream for r in readings} == {"SIMULATOR"}
            assert all(r.quality_status == "VALID" for r in readings)
            recent = [
                r for r in readings if r.recorded_at >= now_mysql_naive() - timedelta(hours=24)
            ]
            assert len(recent) >= 6
            kinetics = await session.scalar(
                select(func.count())
                .select_from(KineticsAssessment)
                .where(KineticsAssessment.session_id == item["session_id"])
            )
            assert int(kinetics or 0) >= 6
            active = await session.get(MS, item["session_id"])
            assert active is not None and active.cumulative_lacs_release_pct > 0

    before = await _snapshot(p21.db)
    async with p21.db.sessionmaker() as session:
        measurement_ids = list(
            await session.scalars(select(WoundMeasurement.id).order_by(WoundMeasurement.id))
        )
    second = await _initialize(p21)
    after = await _snapshot(p21.db)
    assert before == after
    async with p21.db.sessionmaker() as session:
        assert measurement_ids == list(
            await session.scalars(select(WoundMeasurement.id).order_by(WoundMeasurement.id))
        )
    assert [i["last_sampled_at"] for i in second["items"]] == [
        i["last_sampled_at"] for i in body["items"]
    ]
    assert all(i["ai_readiness"]["status"] == "READY" for i in second["items"])


async def test_phase21_insufficient_demo_settings_and_real_patient_isolation(p21):
    body = await _initialize(p21)
    target = _by_wound(body)[body["items"][1]["wound_id"]]
    result = await _initialize(
        p21,
        {"wound_id": target["wound_id"], "mode": "INSUFFICIENT_DEMO"},
    )
    changed = _by_wound(result)[target["wound_id"]]
    assert changed["demo_scenario_mode"] == "INSUFFICIENT_DEMO"
    assert changed["auto_telemetry_enabled"] is False
    assert changed["next_sample_at"] is None
    assert changed["ai_readiness"]["status"] == "INSUFFICIENT"
    assert changed["ai_readiness"]["forecast_eligible"] is False
    assert changed["ai_readiness"]["recent_24h_valid_count"] == 0
    other_readiness = [
        i["ai_readiness"]["status"] for i in result["items"] if i["wound_id"] != target["wound_id"]
    ]
    assert other_readiness == ["READY", "READY", "READY"]
    assert (
        await _count(
            p21.db,
            WoundMeasurement,
            WoundMeasurement.wound_id == target["wound_id"],
            WoundMeasurement.data_source == "SIMULATOR",
        )
        == 1
    )
    assert (
        await _count(
            p21.db,
            SensorReading,
            SensorReading.session_id == target["session_id"],
        )
        == 0
    )

    async with p21.db.sessionmaker() as session:
        target_wound = await session.get(Wound, target["wound_id"])
    assert target_wound is not None
    insufficient_bundle = await orch.execute_verified_pipeline(
        p21.db,
        wound=target_wound,
        question=QUESTIONS[1],
        current_user=p21.doctor,
        settings=p21.settings,
    )
    assert insufficient_bundle.verification.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert insufficient_bundle.verification.failure_category == "INSUFFICIENT_DATA"
    assert insufficient_bundle.verification.task_checks

    before = await _snapshot(p21.db)
    await _initialize(p21, {"wound_id": target["wound_id"], "mode": "INSUFFICIENT_DEMO"})
    assert await _snapshot(p21.db) == before

    # Settings contract is optional per-field and requires at least one field.
    assert (await p21.client.patch(ROOT + "/settings", json={})).status_code == 422
    assert (
        await p21.client.patch(ROOT + "/settings", json={"telemetry_interval_minutes": 4})
    ).status_code == 422
    assert (
        await p21.client.patch(ROOT + "/settings", json={"telemetry_interval_minutes": 181})
    ).status_code == 422
    assert (
        await p21.client.patch(ROOT + "/patients/" + str(target["wound_id"]), json={})
    ).status_code == 422
    patched = await p21.client.patch(
        ROOT + "/settings",
        json={"telemetry_interval_minutes": 45, "global_auto_telemetry_enabled": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["telemetry_interval_minutes"] == 45
    assert patched.json()["global_auto_telemetry_enabled"] is False
    assert all(i["next_sample_at"] is None for i in patched.json()["items"])
    assert patched.json()["global_auto_rotate_enabled"] is True

    enabled = await p21.client.patch(
        ROOT + "/settings",
        json={"global_auto_telemetry_enabled": True, "telemetry_interval_minutes": 30},
    )
    assert enabled.status_code == 200
    other = _by_wound(enabled.json())[
        next(i["wound_id"] for i in enabled.json()["items"] if i["wound_id"] != target["wound_id"])
    ]
    patient_patch = await p21.client.patch(
        ROOT + "/patients/" + str(other["wound_id"]), json={"auto_telemetry_enabled": False}
    )
    assert patient_patch.status_code == 200
    changed_other = _by_wound(patient_patch.json())[other["wound_id"]]
    assert changed_other["auto_telemetry_enabled"] is False
    assert changed_other["ai_readiness"]["status"] == "READY"

    # A real (non-simulated) wound can never be initialized, even if a policy-like path exists.
    async with p21.db.sessionmaker() as session:
        real = Patient(
            patient_code="REAL-PHASE21",
            name="真实患者",
            age=50,
            gender="女",
            ward="A",
            attending_doctor="医师",
            is_simulated=False,
        )
        session.add(real)
        await session.flush()
        real_wound = Wound(
            patient_id=real.id,
            wound_code="REAL-PHASE21-WD",
            wound_type="DIABETIC_FOOT",
            wound_site="左足底",
            initial_area_cm2=9.0,
        )
        session.add(real_wound)
        await session.commit()
        real_wound_id = real_wound.id
    before_real = await _snapshot(p21.db)
    denied = await p21.client.post(
        ROOT + "/initialize-demo", json={"wound_id": real_wound_id, "mode": "STANDARD"}
    )
    assert denied.status_code == 404
    assert await _snapshot(p21.db) == before_real


async def _force_due(db, when):
    async with db.sessionmaker() as session:
        await session.execute(update(Policy).values(last_sampled_at=when))
        await session.commit()


async def test_phase21_due_sampling_lease_high_frequency_pause_and_resume(p21, monkeypatch):
    await _initialize(p21)
    monitor = demo.DemoLifecycleMonitor(
        p21.db, p21.pipeline, 30, simulator_adapter=p21.simulator, settings=p21.settings
    )
    monitor.start()
    await asyncio.sleep(0)
    running = await p21.client.get(ROOT)
    assert running.json()["monitor_running"] is True
    assert running.json()["monitor_last_error"] is None
    now = now_mysql_naive()
    await _force_due(p21.db, now - timedelta(minutes=45))
    before = await _count(p21.db, SensorReading)
    await monitor.check(now=now)
    assert await _count(p21.db, SensorReading) == before + 4
    async with p21.db.sessionmaker() as session:
        policies = list(await session.scalars(select(Policy)))
        assert all(p.last_sampled_at == now for p in policies)
        assert all(p.last_sample_error is None for p in policies)
        assert all(
            p.sample_lease_owner is None and p.sample_lease_expires_at is None for p in policies
        )
    # The same due instant cannot sample twice.
    await monitor.check(now=now)
    assert await _count(p21.db, SensorReading) == before + 4

    # An active other-worker lease blocks claiming; an expired lease is takeover-able.
    from app.models import Wound

    async with p21.db.sessionmaker() as session:
        first_wound = await session.scalar(select(Wound).order_by(Wound.id).limit(1))
    assert first_wound is not None
    async with p21.db.sessionmaker() as session:
        await session.execute(
            update(Policy)
            .where(Policy.wound_id == first_wound.id)
            .values(
                last_sampled_at=now - timedelta(hours=2),
                sample_lease_owner="other-live-worker",
                sample_lease_expires_at=now + timedelta(minutes=5),
            )
        )
        await session.commit()
    before_lease = await _count(p21.db, SensorReading)
    await monitor.check(now=now)
    assert await _count(p21.db, SensorReading) == before_lease
    async with p21.db.sessionmaker() as session:
        await session.execute(
            update(Policy)
            .where(Policy.wound_id == first_wound.id)
            .values(sample_lease_expires_at=now - timedelta(seconds=1))
        )
        await session.commit()
    await monitor.check(now=now)
    assert await _count(p21.db, SensorReading) == before_lease + 1

    # High-frequency 3-second streaming suppresses only that wound's low-frequency sample.
    target_wound = first_wound
    paused = asyncio.Event()

    async def sleep_forever(_seconds):
        await paused.wait()

    fake_asyncio = SimpleNamespace(
        create_task=asyncio.create_task,
        CancelledError=asyncio.CancelledError,
        sleep=sleep_forever,
    )
    monkeypatch.setattr(sim_adapter_module, "asyncio", fake_asyncio)
    async with p21.db.sessionmaker() as session:
        await p21.simulator.start_stream(
            p21.db,
            session,
            wound_id=target_wound.id,
            device_uid=None,
            scenario="NORMAL_HEALING",
        )
    for _ in range(50):
        if p21.simulator.is_streaming(await _device_uid_for_wound(p21.db, target_wound.id)):
            break
        await asyncio.sleep(0.01)
    assert p21.simulator.is_streaming(await _device_uid_for_wound(p21.db, target_wound.id))
    assert (
        await _device_uid_for_wound(p21.db, target_wound.id) in p21.simulator.active_device_uids()
    )
    await asyncio.sleep(0.05)
    async with p21.db.sessionmaker() as session:
        await session.execute(
            update(Policy)
            .where(Policy.wound_id == target_wound.id)
            .values(last_sampled_at=now - timedelta(hours=2))
        )
        await session.commit()
    during_stream = await _count(p21.db, SensorReading)
    await monitor.check(now=now_mysql_naive())
    assert await _count(p21.db, SensorReading) == during_stream
    await p21.simulator.stop_stream(await _device_uid_for_wound(p21.db, target_wound.id))
    monkeypatch.undo()
    await monitor.check(now=now_mysql_naive())
    assert await _count(p21.db, SensorReading) == during_stream + 1
    await monitor.close()


async def _device_uid_for_wound(db, wound_id):
    async with db.sessionmaker() as session:
        return await session.scalar(
            select(Device.device_uid)
            .join(MS, MS.device_id == Device.id)
            .where(MS.wound_id == wound_id, MS.status == "ACTIVE")
        )


async def test_phase21_multi_worker_lease_and_expired_takeover(p21):
    await _initialize(p21)
    now = now_mysql_naive()
    await _force_due(p21.db, now - timedelta(hours=1))
    before = await _count(p21.db, SensorReading)
    first, second = await asyncio.gather(
        demo.sample_due_demo_telemetry(
            p21.db, p21.pipeline, p21.simulator, p21.settings, worker_id="worker-a", now=now
        ),
        demo.sample_due_demo_telemetry(
            p21.db, p21.pipeline, p21.simulator, p21.settings, worker_id="worker-b", now=now
        ),
    )
    assert await _count(p21.db, SensorReading) == before + 4
    assert len(set(first) | set(second)) == 4
    assert len(first) + len(second) == 4
    async with p21.db.sessionmaker() as session:
        policies = list(await session.scalars(select(Policy)))
        assert all(p.sample_lease_owner is None for p in policies)
        assert all(p.last_sample_error is None for p in policies)

    async with p21.db.sessionmaker() as session:
        one = await session.scalar(select(Policy).order_by(Policy.wound_id).limit(1))
        assert one is not None
        one.last_sampled_at = now - timedelta(hours=2)
        one.sample_lease_owner = "expired-worker"
        one.sample_lease_expires_at = now - timedelta(seconds=1)
        await session.commit()
        wound_id = one.wound_id
    before_expired = await _count(p21.db, SensorReading)
    sampled = await demo.sample_due_demo_telemetry(
        p21.db, p21.pipeline, p21.simulator, p21.settings, worker_id="new-worker", now=now
    )
    assert sampled == [wound_id]
    assert await _count(p21.db, SensorReading) == before_expired + 1

    # Two full monitor workers starting together sample each due wound exactly once.
    await _force_due(p21.db, now - timedelta(hours=1))
    before_monitors = await _count(p21.db, SensorReading)
    monitor_a = demo.DemoLifecycleMonitor(
        p21.db, p21.pipeline, 30, simulator_adapter=p21.simulator, settings=p21.settings
    )
    monitor_b = demo.DemoLifecycleMonitor(
        p21.db, p21.pipeline, 30, simulator_adapter=p21.simulator, settings=p21.settings
    )
    await asyncio.gather(monitor_a.check(now=now), monitor_b.check(now=now))
    assert await _count(p21.db, SensorReading) == before_monitors + 4
    assert monitor_a.monitor_last_error is None
    assert monitor_b.monitor_last_error is None


async def test_phase21_auto_rotation_continues_sampling_in_new_session(p21):
    body = await _initialize(p21)
    target = body["items"][0]
    async with p21.db.sessionmaker() as session:
        previous = await demo._latest_valid_simulator_reading(
            session, target["wound_id"], now_mysql_naive()
        )
        assert previous is not None
        old_metrics = demo._reading_metrics(previous)
    await demo.set_demo_patch_progress(
        p21.db, p21.pipeline, target["wound_id"], 72, hold_expired=False
    )
    monitor = demo.DemoLifecycleMonitor(
        p21.db, p21.pipeline, 30, simulator_adapter=p21.simulator, settings=p21.settings
    )
    await monitor.check(now=now_mysql_naive())
    async with p21.db.sessionmaker() as session:
        active = await session.scalar(
            select(MS).where(MS.wound_id == target["wound_id"], MS.status == "ACTIVE")
        )
        assert active is not None and active.id != target["session_id"]
        new_rows = list(
            await session.scalars(
                select(SensorReading).where(SensorReading.session_id == active.id)
            )
        )
        assert len(new_rows) == 1
        new = new_rows[0]
        assert new.data_source == "SIMULATOR" and new.quality_status == "VALID"
        assert abs(new.ph_value - old_metrics["ph"]) < 0.5
        assert abs(new.temp_c - old_metrics["temp"]) < 0.5
        assert abs(new.conductivity_ms - old_metrics["conductivity"]) < 2.0
        assert abs(new.humidity_pct - round(conductivity_to_humidity(new.conductivity_ms), 1)) < 1.0


async def _ground_truth(ctx, wound_id, tasks, *, hours=48, requires_forecast=False):
    async with ctx.db.sessionmaker() as session:
        wound = await session.get(Wound, wound_id)
    assert wound is not None
    intent = IntentPlan(
        time_window_hours=hours,
        requested_tasks=tasks,
        requires_forecast=requires_forecast,
        rag_keywords=["创面", "ZFMs", "LACS", "感染", "愈合"],
    )
    trend, healing, evidences = await orch._gather_three_way_evidence(
        ctx.db, wound=wound, intent=intent, settings=ctx.settings
    )
    return ClinicalGroundTruth(
        wound_id=wound.id,
        wound_code=wound.wound_code,
        wound_type=wound.wound_type,
        wound_site=wound.wound_site,
        role=UserRole.DOCTOR,
        intent=intent,
        trend=trend,
        healing=healing,
        evidences=evidences,
    )


async def test_phase21_task_aware_partial_single_insufficient_and_autobind(p21):
    body = await _initialize(p21)
    wound_id = body["items"][2]["wound_id"]
    gt = await _ground_truth(
        p21,
        wound_id,
        ["healing_forecast", "lacs_release", "zfms_activity"],
        requires_forecast=True,
    )
    assert gt.healing.forecast_eligible is True
    assert gt.healing.measurement_count >= 4

    # Safe unique semantic auto-binding: WD-PU-103 baseline area 11.5 cm² binds initial_area_cm2.
    ready = gt.model_copy(deep=True)
    statement = "该患者基线面积 11.5 cm²。"
    draft = StructuredClinicalDraft(
        claims=[DraftClaim(statement=statement, claim_type="OBSERVATION")],
        summary_md=statement,
    )
    auto = verify_clinical_draft(draft, ready)
    assert auto.status == VerificationStatus.CORRECTED
    assert auto.layers[0].passed
    assert any(
        "自动补齐" in note and "initial_area_cm2" in note for note in auto.layers[0].corrections
    )

    # Standard body unit but wrong ref.unit -> normalize ref only and record correction.
    count = gt.healing.measurement_count
    unit_statement = f"累计随访 {count} 次。"
    unit_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement=unit_statement,
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(
                        metric_key="measurement_count",
                        value=float(count),
                        unit="times",
                        time_window="48h",
                        stat_type="value",
                    )
                ],
            )
        ],
        summary_md=unit_statement,
    )
    unit = verify_clinical_draft(unit_draft, ready)
    assert unit.status == VerificationStatus.CORRECTED
    assert any("times" in note and "次" in note for note in unit.layers[0].corrections)
    assert "times" not in unit.verified_markdown.split("> **校验自动修正记录**")[0]

    # Equal-number ambiguity in the same hint group cannot be force-bound.
    ambiguous = ready.model_copy(deep=True)
    ambiguous.healing.initial_area_cm2 = 8.0
    ambiguous.healing.latest_area_cm2 = 8.0
    ambiguous_draft = StructuredClinicalDraft(
        claims=[DraftClaim(statement="面积为 8.0 cm²。", claim_type="OBSERVATION")],
        summary_md="面积为 8.0 cm²。",
    )
    ambiguous_result = verify_clinical_draft(ambiguous_draft, ambiguous)
    assert ambiguous_result.status == VerificationStatus.FAILED
    assert not ambiguous_result.layers[0].passed

    # A compound question with a missing forecast but ready LACS yields PARTIAL, not hard block.
    partial_gt = gt.model_copy(deep=True)
    partial_gt.healing.forecast_eligible = False
    partial_gt.healing.forecast_status = "INSUFFICIENT_DATA"
    partial_gt.healing.predicted_healing_days = None
    partial_gt.healing.predicted_healing_range_days = None
    partial_gt.healing.missing_sufficiency_items = ["创面宏观测量随访不足，无法外推愈合周期"]
    local = orch._build_local_clinical_draft("预测创面愈合周期与 4% LACS 释药状态", partial_gt)
    partial = verify_clinical_draft(local, partial_gt)
    assert partial.status == VerificationStatus.PARTIAL
    assert partial.failure_category is None
    checks = {c.task_key: c.status for c in partial.task_checks}
    assert checks["healing_forecast"] == "INSUFFICIENT"
    assert checks["lacs_release"] == "READY" and checks["zfms_activity"] == "READY"
    assert partial.missing_data and "愈合" in partial.summary_reason
    assert "预计参考愈合周期" not in partial.verified_markdown
    assert "不输出预计愈合天数" in partial.verified_markdown

    # A single forecast-only question is still hard-blocked with INSUFFICIENT_DATA.
    single_gt = partial_gt.model_copy(deep=True)
    single_gt.intent.requested_tasks = ["healing_forecast"]
    single = verify_clinical_draft(
        orch._build_local_clinical_draft("预测创面愈合周期", single_gt), single_gt
    )
    assert single.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert single.failure_category == "INSUFFICIENT_DATA"
    assert single.missing_data
    assert {c.task_key for c in single.task_checks} == {"healing_forecast"}

    # Multi-layer failure retains all failing layer reasons and classifies by severity.
    bad_gt = gt.model_copy(deep=True)
    assert bad_gt.evidences
    valid_cid = bad_gt.evidences[0].citation_id
    bad_draft = StructuredClinicalDraft(
        claims=[
            DraftClaim(
                statement="创面 pH 1.23 pH。",
                claim_type="OBSERVATION",
                metric_refs=[
                    MetricReference(metric_key="ph", value=1.23, unit="pH", time_window="48h")
                ],
                citation_ids=[],
            )
        ],
        summary_md=f"创面 pH 1.23 pH，结合证据[{valid_cid}]。",
    )
    bad = verify_clinical_draft(bad_draft, bad_gt)
    assert bad.status == VerificationStatus.FAILED
    assert bad.failure_category in {"NUMERIC_BINDING", "CITATION_ERROR"}
    assert "数值冲突" in bad.summary_reason
    assert "引用" in bad.summary_reason
    numeric_only = bad_draft.model_copy(deep=True)
    numeric_only.summary_md = "创面 pH 1.23 pH。"
    numeric_only_result = verify_clinical_draft(numeric_only, bad_gt)
    assert numeric_only_result.failure_category == "NUMERIC_BINDING"


async def test_phase21_online_ai_fallback_local_rechecks_and_records_engine(p21):
    await _initialize(p21)
    from app.core.config import Settings

    llm_settings = Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key="mock-llm-key",
        ai_base_url="https://mock-llm.local/v1",
        ai_model="mock-qwen",
        ai_max_repair_retries=1,
        embedding_api_key=None,
    )
    async with p21.db.sessionmaker() as session:
        wound = await session.scalar(select(Wound).where(Wound.wound_code == "WD-PU-103"))
    assert wound is not None
    state = {"mode": "invalid_json", "draft_calls": 0}

    intent_content = json.dumps(
        {
            "time_window_hours": 24,
            "run_trend": True,
            "run_healing": True,
            "run_rag": True,
            "rag_keywords": ["微环境", "感染"],
            "recommended_charts": ["microenv_trend"],
            "question_focus": "infection",
            "requires_forecast": False,
            "requested_tasks": ["microenv_interpretation", "infection_trend"],
        }
    )

    def transport_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        system_text = body["messages"][0]["content"]
        if "Intent Router" in system_text:
            content = intent_content
        elif "clinical wound decision synthesizer" not in system_text:
            content = "wound microenvironment infection ZFMs LACS healing"
        elif state["mode"] == "invalid_json":
            state["draft_calls"] += 1
            content = "not-valid-json"
        else:
            state["draft_calls"] += 1
            content = json.dumps(
                {
                    "claims": [
                        {
                            "statement": "创面 pH 5.55。",
                            "claim_type": "OBSERVATION",
                            "metric_refs": [
                                {
                                    "metric_key": "ph",
                                    "value": 5.55,
                                    "unit": "pH",
                                    "time_window": "24h",
                                    "stat_type": "latest",
                                }
                            ],
                            "citation_ids": [],
                        }
                    ],
                    "summary_md": "创面 pH 5.55。",
                }
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    transport = httpx.MockTransport(transport_handler)
    bundle = await orch.execute_verified_pipeline(
        p21.db,
        wound=wound,
        question="评估近 24h 感染风险趋势与关键微环境拐点",
        current_user=p21.doctor,
        settings=llm_settings,
        transport=transport,
    )
    assert bundle.verification.status in {VerificationStatus.PASSED, VerificationStatus.CORRECTED}
    assert bundle.verification.engine_used == "local-deterministic-v1"
    assert bundle.verification.fallback_reason == (
        "在线模型输出格式异常，已切换本地确定性引擎并重新通过五层校验"
    )
    assert bundle.model_used == "local-deterministic-v1"
    assert state["draft_calls"] == 1
    assert bundle.verification.task_checks

    # Recoverable online numeric-binding failure: local deterministic recheck, no repair wait.
    state.update(mode="numeric", draft_calls=0)
    fallback = await orch.execute_verified_pipeline(
        p21.db,
        wound=wound,
        question="评估近 24h 感染风险趋势与关键微环境拐点",
        current_user=p21.doctor,
        settings=llm_settings,
        transport=transport,
    )
    assert fallback.repair_retry_count == 0
    assert state["draft_calls"] == 1
    assert fallback.verification.status in {VerificationStatus.PASSED, VerificationStatus.CORRECTED}
    assert fallback.verification.engine_used == "local-deterministic-v1"
    assert fallback.verification.fallback_reason == (
        "在线模型结构化绑定未通过，已切换本地确定性引擎并重新通过五层校验"
    )
    assert fallback.verification.layers and all(
        layer.passed for layer in fallback.verification.layers
    )


async def _shift_history_back(db, hours: int) -> None:
    delta = timedelta(hours=hours)
    async with db.sessionmaker() as session:
        for row in await session.scalars(select(SensorReading)):
            row.recorded_at = row.recorded_at - delta
        for row in await session.scalars(select(KineticsAssessment)):
            row.assessed_at = row.assessed_at - delta
        for row in await session.scalars(select(WoundMeasurement)):
            row.measured_at = row.measured_at - delta
        for row in await session.scalars(select(CareEvent)):
            row.occurred_at = row.occurred_at - delta
        for row in await session.scalars(select(MS)):
            row.started_at = row.started_at - delta
            if row.ended_at is not None:
                row.ended_at = row.ended_at - delta
            if row.lacs_last_assessed_at is not None:
                row.lacs_last_assessed_at = row.lacs_last_assessed_at - delta
        await session.commit()


async def test_phase21_16_question_matrix_and_49h_96h_downtime_gating(p21):
    body = await _initialize(p21)
    async with p21.db.sessionmaker() as session:
        wounds = {
            wound.id: wound
            for wound in await session.scalars(
                select(Wound).where(Wound.id.in_([i["wound_id"] for i in body["items"]]))
            )
        }
    statuses = []
    for item in body["items"]:
        wound = wounds[item["wound_id"]]
        for question in QUESTIONS:
            bundle = await orch.execute_verified_pipeline(
                p21.db,
                wound=wound,
                question=question,
                current_user=p21.doctor,
                settings=p21.settings,
            )
            statuses.append((item["wound_code"], question, bundle.verification.status.value))
            assert bundle.verification.engine_used == "local-deterministic-v1"
            assert bundle.verification.fallback_reason is None
    passed = sum(status == "passed" for _, _, status in statuses)
    usable = sum(status in {"passed", "partial", "corrected"} for _, _, status in statuses)
    assert passed >= 13, statuses
    assert usable >= 16 * 0.95, statuses

    # At 49h without maintenance, 48h/24h windows are empty and every quick prompt gates.
    await _shift_history_back(p21.db, 49)
    for item in body["items"]:
        wound = wounds[item["wound_id"]]
        for question in QUESTIONS:
            bundle = await orch.execute_verified_pipeline(
                p21.db,
                wound=wound,
                question=question,
                current_user=p21.doctor,
                settings=p21.settings,
            )
            assert bundle.verification.status == VerificationStatus.INSUFFICIENT_EVIDENCE, (
                item["wound_code"],
                question,
                bundle.verification.status,
            )
            assert bundle.verification.failure_category == "INSUFFICIENT_DATA"
    overview_49 = (await p21.client.get(ROOT)).json()
    assert all(i["ai_readiness"]["status"] == "INSUFFICIENT" for i in overview_49["items"])

    await _shift_history_back(p21.db, 47)
    for item in body["items"]:
        wound = wounds[item["wound_id"]]
        for question in QUESTIONS:
            bundle = await orch.execute_verified_pipeline(
                p21.db,
                wound=wound,
                question=question,
                current_user=p21.doctor,
                settings=p21.settings,
            )
            assert bundle.verification.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    overview_96 = (await p21.client.get(ROOT)).json()
    assert all(i["ai_readiness"]["status"] == "INSUFFICIENT" for i in overview_96["items"])


async def test_phase21_downtime_sampling_does_not_backfill_missing_history(p21):
    await _initialize(p21)
    now = now_mysql_naive()
    async with p21.db.sessionmaker() as session:
        await session.execute(update(Policy).values(last_sampled_at=now - timedelta(hours=49)))
        await session.commit()
    before = await _count(p21.db, SensorReading)
    monitor = demo.DemoLifecycleMonitor(
        p21.db, p21.pipeline, 30, simulator_adapter=p21.simulator, settings=p21.settings
    )
    await monitor.check(now=now)
    assert await _count(p21.db, SensorReading) == before + 4
    async with p21.db.sessionmaker() as session:
        recent = list(
            await session.scalars(
                select(SensorReading).where(SensorReading.recorded_at >= now - timedelta(minutes=1))
            )
        )
        assert len(recent) == 4
        assert all(row.data_source == "SIMULATOR" for row in recent)
        policies = list(await session.scalars(select(Policy)))
        assert all(p.last_sampled_at == now for p in policies)
    # One fresh point per wound — no 49h/30min synthetic catch-up samples.
    assert await _count(p21.db, SensorReading) == before + 4


async def test_phase21_demo_sim_only_requires_all_three_conditions(p21, monkeypatch):
    seen: list[str] = []
    original_trend = orch.analyze_wound_trends

    async def trend_spy(*args, **kwargs):
        seen.append(kwargs.get("source_policy"))
        return await original_trend(*args, **kwargs)

    monkeypatch.setattr(orch, "analyze_wound_trends", trend_spy)
    async with p21.db.sessionmaker() as session:
        wound = await session.scalar(select(Wound).where(Wound.wound_code == "WD-PU-103"))
    assert wound is not None

    # Seeded SIMULATOR measurements without the init prefix must NOT switch policy.
    await _ground_truth(p21, wound.id, ["microenv_interpretation"])
    assert seen[-1] == "auto"

    body = await _initialize(p21)
    await _ground_truth(p21, wound.id, ["microenv_interpretation"])
    assert seen[-1] == "demo_sim_only"

    # Adding real hardware telemetry to an initialized simulated wound must keep policy auto.
    async with p21.db.sessionmaker() as session:
        active = await session.scalar(
            select(MS).where(MS.wound_id == wound.id, MS.status == "ACTIVE")
        )
        assert active is not None
        latest_reading = await session.scalar(
            select(SensorReading)
            .where(SensorReading.session_id == active.id)
            .order_by(SensorReading.id.desc())
            .limit(1)
        )
        latest_kin = await session.scalar(
            select(KineticsAssessment)
            .where(KineticsAssessment.session_id == active.id)
            .order_by(KineticsAssessment.id.desc())
            .limit(1)
        )
        assert latest_reading is not None and latest_kin is not None
        real_fields = (
            "ph_value",
            "ros_umol",
            "glucose_mmol",
            "temp_c",
            "humidity_pct",
            "conductivity_ms",
            "raw_ph_ocp_mv",
            "raw_glucose_na",
            "raw_ros_dpv_na",
            "raw_ide_impedance_ohm",
            "raw_hex_frame",
            "calibration_version",
            "metric_quality_json",
            "quality_flags_json",
        )
        real = SensorReading(
            session_id=active.id,
            seq_no=64000,
            source_stream="CLINICAL",
            recorded_at=now_mysql_naive(),
            data_source="HARDWARE_WIFI",
            quality_status="VALID",
            **{key: getattr(latest_reading, key) for key in real_fields},
        )
        session.add(real)
        await session.flush()
        session.add(
            KineticsAssessment(
                reading_id=real.id,
                session_id=active.id,
                model_version=latest_kin.model_version,
                lacs_release_rate_pct=latest_kin.lacs_release_rate_pct,
                zfms_pod_activity=latest_kin.zfms_pod_activity,
                zfms_sod_activity=latest_kin.zfms_sod_activity,
                wound_stage=latest_kin.wound_stage,
                risk_score=latest_kin.risk_score,
                assessed_at=now_mysql_naive(),
            )
        )
        await session.commit()
    mixed = await _ground_truth(p21, wound.id, ["microenv_interpretation"])
    assert seen[-1] == "auto"
    assert mixed.trend.context_mode == "CLINICAL"
    assert mixed.trend.real_valid_count >= 1
    assert mixed.trend.simulated_excluded_count > 0
    assert mixed.healing.context_mode == "CLINICAL"

    # A non-simulated patient cannot get the demo-only override even with init-prefix rows.
    other = next(i for i in body["items"] if i["wound_id"] != wound.id)
    async with p21.db.sessionmaker() as session:
        patient = await session.get(Patient, other["patient_id"])
        assert patient is not None
        patient.is_simulated = False
        await session.commit()
    await _ground_truth(p21, other["wound_id"], ["microenv_interpretation"])
    assert seen[-1] == "auto"

    readiness_seen: list[str] = []
    original_demo_trend = demo.analyze_wound_trends

    async def readiness_spy(*args, **kwargs):
        readiness_seen.append(kwargs.get("source_policy"))
        return await original_demo_trend(*args, **kwargs)

    monkeypatch.setattr(demo, "analyze_wound_trends", readiness_spy)
    await demo._readiness_for_wound(p21.db, wound.id, wound.wound_type, p21.settings)
    assert readiness_seen[-1] == "auto"
    await demo._readiness_for_wound(p21.db, other["wound_id"], other["wound_type"], p21.settings)
    assert readiness_seen[-1] == "auto"


async def test_phase21_measurement_threshold_and_chinese_task_labels_match_healing(p21):
    assert sufficiency.REQUIRED_MEASUREMENT_COUNT == 2
    assert sufficiency.REQUIRED_MEASUREMENT_SPAN_HOURS == 24.0
    body = await _initialize(p21)
    gt = await _ground_truth(
        p21,
        body["items"][0]["wound_id"],
        ["healing_forecast", "area_change"],
        requires_forecast=True,
    )
    # Exact healing_service boundary: 2 visits over 24h must be READY, not LIMITED.
    gt.healing.measurement_count = 2
    gt.healing.measurement_span_hours = 24.0
    gt.healing.forecast_eligible = True
    gt.healing.forecast_status = "ELIGIBLE"
    readiness = sufficiency.evaluate_wound_readiness(gt.trend, gt.healing, gt.evidences)
    statuses = {c.task_key: c.status for c in readiness.task_checks}
    assert statuses["healing_forecast"] == "READY"
    assert statuses["area_change"] == "READY"
    assert readiness.required_measurement_count == 2
    assert readiness.required_measurement_span_hours == 24.0
    assert "个体愈合周期预测" in readiness.supported_tasks
    assert "微环境综合解读" in readiness.supported_tasks
    assert "healing_forecast" not in readiness.supported_tasks
    assert all("_" not in label for label in readiness.supported_tasks + readiness.limited_tasks)
    # Internal task_checks retain stable English keys and Chinese labels.
    assert readiness.task_checks[0].task_key in sufficiency.TASK_KEYS
    assert readiness.task_checks[0].label in sufficiency.TASK_LABELS.values()


async def test_phase21_fixed_clock_16_question_matrix_deterministic_and_no_cross_metric_conflict(
    db_manager, test_settings, monkeypatch
):
    """Fixed-clock regression for the historical 13/16 pH 7.06 vs 7.05 stat-label false positive.

    At 2026-06-01T02:25:00, WD-SSI-102's deterministic evolved series yields pH latest=7.06 /
    mean=7.05 alongside conductivity mean=7.06. Repeated runs on the same fixed clock must pass
    16/16 with identical evidence snapshots, drafts, metric_refs, and verification details.
    """
    from datetime import datetime

    from app.models import base as models_base
    from app.services import clinical_service, demo_readiness, seed_service
    from app.services.ai import healing_service, trend_service
    from app.services.telemetry import validator as telemetry_validator
    from app.services.telemetry.consumers import analytics as telemetry_analytics

    fixed_now = datetime(2026, 6, 1, 2, 25, 0)
    for mod in (
        models_base,
        demo,
        demo_readiness,
        trend_service,
        healing_service,
        clinical_service,
        seed_service,
        sim_adapter_module,
        telemetry_validator,
        telemetry_analytics,
    ):
        if hasattr(mod, "now_mysql_naive"):
            monkeypatch.setattr(mod, "now_mysql_naive", lambda _n=fixed_now: _n)

    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(test_settings, db_manager)
    app.state.telemetry_pipeline.broker.broadcast_event = AsyncMock(return_value=1)
    async with db_manager.sessionmaker() as session:
        user = await session.scalar(select(User).where(User.role == "DOCTOR"))
        assert user is not None
        doctor = TokenPayload(user.id, user.username, user.full_name, UserRole.DOCTOR, None)

    try:
        overview = await demo.initialize_demo_scenario(
            db_manager,
            app.state.telemetry_pipeline,
            app.state.simulator_adapter,
            doctor,
            mode="STANDARD",
            settings=test_settings,
        )
        async with db_manager.sessionmaker() as session:
            wounds = {
                wound.id: wound
                for wound in await session.scalars(
                    select(Wound).where(Wound.id.in_([i.wound_id for i in overview.items]))
                )
            }

        async def _run_matrix_snapshot():
            snapshot = []
            for item in overview.items:
                wound = wounds[item.wound_id]
                for question in QUESTIONS:
                    bundle = await orch.execute_verified_pipeline(
                        db_manager,
                        wound=wound,
                        question=question,
                        current_user=doctor,
                        settings=test_settings,
                    )
                    draft = orch._build_local_clinical_draft(question, bundle.ground_truth)
                    snapshot.append(
                        {
                            "wound_code": item.wound_code,
                            "question": question,
                            "status": bundle.verification.status.value,
                            "engine": bundle.verification.engine_used,
                            "fallback_reason": bundle.verification.fallback_reason,
                            "metrics": {
                                k: (v.latest, v.mean, v.min_val, v.max_val)
                                for k, v in bundle.ground_truth.trend.metrics.items()
                            },
                            "claims": [c.model_dump() for c in draft.claims],
                            "layers": [
                                (layer.layer, layer.passed, layer.message, list(layer.corrections))
                                for layer in bundle.verification.layers
                            ],
                        }
                    )
            return snapshot

        first_run = await _run_matrix_snapshot()
        second_run = await _run_matrix_snapshot()
    finally:
        await app.state.simulator_adapter.shutdown_all()

    assert first_run == second_run
    assert all(entry["status"] == "passed" for entry in first_run), [
        (e["wound_code"], e["question"], e["status"], e["layers"][0])
        for e in first_run
        if e["status"] != "passed"
    ]
    assert all(entry["engine"] == "local-deterministic-v1" for entry in first_run)
    assert all(entry["fallback_reason"] is None for entry in first_run)

    # Confirm the fixed clock genuinely exercises the pH 7.06 vs 7.05 cross-metric scenario.
    ssi_entry = next(
        e for e in first_run if e["wound_code"] == "WD-SSI-102" and e["question"] == QUESTIONS[0]
    )
    ph_latest, ph_mean, _, _ = ssi_entry["metrics"]["ph"]
    assert (ph_latest, ph_mean) == (7.06, 7.05)
