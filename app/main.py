"""FastAPI application entrypoint and lifespan manager for 微酶智护 (`weimei-zhihu`)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.logging import configure_logging, get_logger
from app.services.demo_lifecycle_service import (
    DemoLifecycleMonitor,
    ensure_demo_policies_initialized,
)
from app.services.rag.batch_importer import BatchImportManager
from app.services.rag.bm25_index import close_bm25_index, get_bm25_index
from app.services.rag.ingestion import rebuild_knowledge_assertions
from app.services.rag.jobs import RagJobs
from app.services.rag.pubmed_importer import PubMedBatches
from app.services.rag.vector_store import close_vector_stores
from app.services.rag.workers import run_blocking, start_workers, stop_workers
from app.services.seed_service import seed_demo_data_if_empty
from app.services.telemetry.adapters.mqtt_adapter import MqttTelemetryAdapter
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
from app.services.telemetry.pipeline import TelemetryPipeline

logger = get_logger(__name__)
WEB_DIST_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage DB engine pool, telemetry adapters, optional demo seeding, and clean shutdown."""
    configure_logging()
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    db: DatabaseManager = getattr(app.state, "db", None) or DatabaseManager(settings)

    pipeline = getattr(app.state, "telemetry_pipeline", None) or TelemetryPipeline()
    simulator = getattr(app.state, "simulator_adapter", None) or SimulatorAdapter(pipeline)
    mqtt_adapter = getattr(app.state, "mqtt_adapter", None) or MqttTelemetryAdapter(
        settings, pipeline
    )

    app.state.settings = settings
    app.state.db = db
    app.state.telemetry_pipeline = pipeline
    app.state.simulator_adapter = simulator
    app.state.mqtt_adapter = mqtt_adapter

    app.state.batch_imports = BatchImportManager(db, settings)
    start_workers(settings.rag_max_worker_threads)
    await run_blocking(get_bm25_index, settings)
    await mqtt_adapter.start()
    if settings.auto_seed_demo_data:
        try:
            await seed_demo_data_if_empty(db, settings)
        except Exception as exc:
            logger.warning("demo_seed_failed", error=str(exc))

    monitor = DemoLifecycleMonitor(
        db,
        pipeline,
        settings.demo_lifecycle_check_interval_seconds,
        simulator_adapter=simulator,
        settings=settings,
    )
    app.state.demo_lifecycle_monitor = monitor
    async with db.sessionmaker() as demo_session:
        await ensure_demo_policies_initialized(demo_session, settings)
        await demo_session.commit()
    await monitor.check()
    try:
        async with db.sessionmaker() as rag_session:
            rebuilt_chunks = await rebuild_knowledge_assertions(rag_session, only_outdated=True)
            if rebuilt_chunks > 0:
                logger.info("startup_rag_assertions_healed", updated_chunks=rebuilt_chunks)
    except Exception as exc:
        logger.warning("startup_rag_assertions_rebuild_failed", error=str(exc))

    logger.info(
        "weimei_zhihu_started",
        env=settings.app_env,
        db_backend=settings.db_backend,
        ai_llm_enabled=settings.ai_llm_enabled,
        rag_hybrid_enabled=settings.rag_hybrid_enabled,
    )
    if settings.app_env != "test":
        monitor.start()
    try:
        await app.state.batch_imports.recover()
        if settings.app_env != "test":
            app.state.batch_imports.start_cleanup()
        yield
    finally:
        await monitor.close()
        await app.state.batch_imports.close()
        await app.state.rag_jobs.close()
        await run_blocking(close_vector_stores)
        await run_blocking(close_bm25_index)
        await stop_workers()
        await simulator.shutdown_all()
        await mqtt_adapter.stop()
        await db.close()
    logger.info("weimei_zhihu_stopped")


def create_app(
    settings: Settings | None = None,
    db: DatabaseManager | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(
        title="微酶智护 (Weimei Zhihu)",
        version="0.1.0",
        description=("ZFMs 纳米酶智能促愈贴片五维可视化监测与 Verify-Before-Emit AI 临床决策平台"),
        lifespan=lifespan,
    )
    app.state.rag_jobs = RagJobs()
    app.state.pubmed_batches = PubMedBatches(app.state.rag_jobs)
    if settings is not None:
        app.state.settings = settings
    if db is not None:
        app.state.db = db

    pipeline = TelemetryPipeline()
    app.state.telemetry_pipeline = pipeline
    app.state.simulator_adapter = SimulatorAdapter(pipeline)

    app.include_router(api_router)

    if WEB_DIST_DIR.exists():
        assets_dir = WEB_DIST_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @app.get("/", include_in_schema=False)
        async def spa_index() -> FileResponse:
            return FileResponse(WEB_DIST_DIR / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            candidate = WEB_DIST_DIR / full_path
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(WEB_DIST_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
