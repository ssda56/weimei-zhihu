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

logger = get_logger(__name__)
WEB_DIST_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage DB engine pool and clean shutdown."""
    configure_logging()
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    db: DatabaseManager = getattr(app.state, "db", None) or DatabaseManager(settings)

    app.state.settings = settings
    app.state.db = db

    logger.info(
        "weimei_zhihu_started",
        env=settings.app_env,
        db_backend=settings.db_backend,
        ai_llm_enabled=settings.ai_llm_enabled,
        rag_hybrid_enabled=settings.rag_hybrid_enabled,
    )
    yield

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
        description=(
            "ZFMs 纳米酶智能促愈贴片五维可视化监测与 Verify-Before-Emit AI 临床决策平台"
        ),
        lifespan=lifespan,
    )
    if settings is not None:
        app.state.settings = settings
    if db is not None:
        app.state.db = db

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
