"""Async SQLAlchemy 2.0 database engine and session management."""

from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings


def enable_sqlite_foreign_keys(engine: AsyncEngine) -> None:
    """Enable SQLite FK enforcement on every new physical connection."""

    @event.listens_for(engine.sync_engine, "connect")
    def _enable(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


class DatabaseManager:
    """Manages the async SQLAlchemy engine and session factory for `weimei_db`."""

    def __init__(self, settings: Settings | None = None, engine: AsyncEngine | None = None) -> None:
        self._settings = settings or get_settings()
        self._engine = engine or self._build_engine()
        self._sessionmaker = async_sessionmaker(self._engine, expire_on_commit=False)

    def _build_engine(self) -> AsyncEngine:
        url = self._settings.build_database_url()
        if self._settings.db_backend == "sqlite":
            engine = create_async_engine(url, echo=False)
            enable_sqlite_foreign_keys(engine)
            return engine
        return create_async_engine(
            url,
            pool_size=4,
            max_overflow=6,
            pool_pre_ping=True,
            pool_recycle=240,
            connect_args={
                "connect_timeout": 10,
                "init_command": "SET time_zone = '+08:00', wait_timeout = 300",
            },
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        return self._sessionmaker

    async def get_session(self) -> AsyncIterator[AsyncSession]:
        async with self._sessionmaker() as session:
            yield session

    async def close(self) -> None:
        await self._engine.dispose()
