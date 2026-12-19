"""Shared pytest fixtures using real in-memory aiosqlite SQLAlchemy tables."""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.core.database import DatabaseManager, enable_sqlite_foreign_keys
from app.models import Base


@pytest.fixture
async def sqlite_engine() -> AsyncIterator[AsyncEngine]:
    """Create all 17 ORM tables in an isolated in-memory SQLite database."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    enable_sqlite_foreign_keys(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def test_settings() -> Settings:
    """Isolated offline settings for unit tests."""
    return Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        ai_api_key=None,
        embedding_api_key=None,
    )


@pytest.fixture
def db_manager(test_settings: Settings, sqlite_engine: AsyncEngine) -> DatabaseManager:
    """DatabaseManager backed by the in-memory SQLite engine."""
    return DatabaseManager(settings=test_settings, engine=sqlite_engine)


@pytest.fixture
def elapsed_telemetry_shift(monkeypatch: pytest.MonkeyPatch) -> None:
    """Observe synthetic multi-hour acquisition sequences after the last simulated capture."""
    from datetime import timedelta

    from app.models.base import now_mysql_naive
    from app.services.telemetry import validator
    from app.services.telemetry.consumers import analytics

    end = now_mysql_naive() + timedelta(hours=7)
    monkeypatch.setattr(validator, "now_mysql_naive", lambda: end)
    monkeypatch.setattr(analytics, "now_mysql_naive", lambda: end)
