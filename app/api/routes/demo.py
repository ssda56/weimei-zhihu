"""Management of seeded simulated patients only."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import require_doctor
from app.core.security import TokenPayload
from app.schemas.demo import (
    DemoLifecycleOverviewResponse,
    DemoProgress,
    DemoReset,
    GlobalSettings,
    InitializeDemo,
    PatientSettings,
)
from app.services.demo_lifecycle_service import (
    initialize_demo_scenario,
    overview,
    reset_demo_scenario,
    rotate_demo_patch_now,
    set_demo_patch_progress,
    update_demo_settings,
    update_patient_demo_settings,
)

router = APIRouter(prefix="/demo/patch-lifecycle", tags=["demo"])
Doctor = Annotated[TokenPayload, Depends(require_doctor)]


def _overview_args(request: Request) -> dict:
    state = request.app.state
    return {"settings": state.settings, "simulator": state.simulator_adapter}


@router.get("")
async def get_lifecycle(request: Request, doctor: Doctor) -> DemoLifecycleOverviewResponse:
    return await overview(request.app.state.db, **_overview_args(request))


@router.patch("/settings")
async def settings(
    request: Request, doctor: Doctor, payload: GlobalSettings
) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    await update_demo_settings(
        state.db,
        state.telemetry_pipeline,
        global_auto_rotate_enabled=payload.global_auto_rotate_enabled,
        global_auto_telemetry_enabled=payload.global_auto_telemetry_enabled,
        telemetry_interval_minutes=payload.telemetry_interval_minutes,
    )
    return await overview(state.db, **_overview_args(request))


@router.patch("/patients/{wound_id}")
async def patient(
    request: Request, doctor: Doctor, wound_id: int, payload: PatientSettings
) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    await update_patient_demo_settings(
        state.db,
        state.telemetry_pipeline,
        wound_id,
        auto_rotate_enabled=payload.auto_rotate_enabled,
        auto_telemetry_enabled=payload.auto_telemetry_enabled,
    )
    return await overview(state.db, **_overview_args(request))


@router.post("/initialize-demo")
async def initialize_demo(
    request: Request, doctor: Doctor, payload: InitializeDemo | None = None
) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    data = payload or InitializeDemo()
    return await initialize_demo_scenario(
        state.db,
        state.telemetry_pipeline,
        state.simulator_adapter,
        doctor,
        wound_id=data.wound_id,
        mode=data.mode,
        settings=state.settings,
    )


@router.post("/patients/{wound_id}/rotate")
async def rotate(request: Request, doctor: Doctor, wound_id: int) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    await rotate_demo_patch_now(state.db, state.telemetry_pipeline, wound_id, doctor)
    return await overview(state.db, **_overview_args(request))


@router.post("/patients/{wound_id}/progress")
async def progress(
    request: Request, doctor: Doctor, wound_id: int, payload: DemoProgress
) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    await set_demo_patch_progress(
        state.db,
        state.telemetry_pipeline,
        wound_id,
        payload.used_hours,
        hold_expired=payload.hold_expired,
    )
    return await overview(state.db, **_overview_args(request))


@router.post("/reset")
async def reset(
    request: Request, doctor: Doctor, payload: DemoReset | None = None
) -> DemoLifecycleOverviewResponse:
    state = request.app.state
    await reset_demo_scenario(
        state.db,
        state.telemetry_pipeline,
        state.simulator_adapter,
        doctor,
        wound_id=payload.wound_id if payload else None,
    )
    return await overview(state.db, **_overview_args(request))
