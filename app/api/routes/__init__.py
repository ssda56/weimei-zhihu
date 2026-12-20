"""Root API v1 router aggregating all domain routers and metadata endpoints."""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import get_app_settings
from app.api.routes import ai, alerts, auth, demo, patients, rag, telemetry
from app.core.config import Settings
from app.core.metrics import METRIC_REGISTRY
from app.schemas import HealthResponse, MetricSpecResponse

router = APIRouter(prefix="/api/v1")


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health_check(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> HealthResponse:
    """Return service liveness and runtime capability flags."""
    return HealthResponse(
        status="ok",
        app_env=settings.app_env,
        db_backend=settings.db_backend,
        ai_llm_enabled=settings.ai_llm_enabled,
        rag_hybrid_enabled=settings.rag_hybrid_enabled,
    )


@router.get("/meta/metrics", response_model=list[MetricSpecResponse], tags=["system"])
async def list_metric_specs() -> list[MetricSpecResponse]:
    """Return the canonical 6-metric microenvironment registry."""
    return [MetricSpecResponse(**asdict(spec)) for spec in METRIC_REGISTRY.values()]


router.include_router(auth.router)
router.include_router(demo.router)
router.include_router(patients.router)
router.include_router(telemetry.router)
router.include_router(alerts.router)
router.include_router(rag.router)
router.include_router(ai.router)
