"""Offline FTS5 acceptance on real SQLAlchemy rows and local SQLite files."""

import asyncio
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import KnowledgeChunk, KnowledgeDoc
from app.services.rag import DocumentMetadata, bm25_index, ingest_document
from app.services.rag.bm25_index import MedicalBM25Index, get_bm25_index
from app.services.rag.ingestion import CURRENT_ASSERTIONS_VERSION, rebuild_knowledge_assertions


@contextmanager
def _trace(manager: DatabaseManager, params: list[Any] | None = None) -> Iterator[list[str]]:
    queries: list[str] = []

    def record(conn: Any, cursor: Any, sql: str, *args: Any) -> None:
        queries.append(sql.lower())
        if params is not None:
            params.append(args[0])

    engine = manager.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield queries
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def _upload(db: AsyncSession, settings: Settings, title: str, body: str) -> int:
    result = await ingest_document(
        db,
        filename="paper.md",
        content_bytes=body.encode(),
        metadata=DocumentMetadata(title=title),
        settings=settings,
    )
    return result.doc_id


async def test_only_dirty_documents(
    db_manager: DatabaseManager, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with db_manager.sessionmaker() as db:
        first = await _upload(db, test_settings, "第一篇", "糖尿病足换药。")
        spy = Mock(wraps=bm25_index.tokenize_medical_text)
        monkeypatch.setattr(bm25_index, "tokenize_medical_text", spy)
        second = await _upload(db, test_settings, "第二篇", "术后复查。")
        idx = get_bm25_index()
        assert spy.call_count == 1 and "第二篇" in spy.call_args.args[0]
        spy.reset_mock()
        await db.execute(
            text(
                "UPDATE t_knowledge_chunk SET content='术后清创。' "
                "WHERE doc_id=:id AND chunk_role='CHILD'"
            ),
            {"id": second},
        )
        await db.commit()
        assert await idx.sync_from_db(db) == 2
        assert spy.call_count == 1 and "术后清创" in spy.call_args.args[0]
        assert idx.search("清创")[0][0].doc_id == second
        assert idx.search("复查") == []
        spy.reset_mock()
        await db.execute(text("DELETE FROM t_knowledge_doc WHERE id=:id"), {"id": first})
        await db.commit()
        assert await idx.sync_from_db(db) == 1
        spy.assert_not_called()
        assert idx.search("糖尿病足") == []


async def test_disk_restart_and_recovery(
    db_manager: DatabaseManager,
    test_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "fts.sqlite3"
    async with db_manager.sessionmaker() as db:
        await _upload(db, test_settings, "术后", "术后切口 SSI 渗出液。")
        with closing(MedicalBM25Index(path)) as index:
            assert await index.sync_from_db(db) == 1
        spy = Mock(wraps=bm25_index.tokenize_medical_text)
        monkeypatch.setattr(bm25_index, "tokenize_medical_text", spy)
        params: list[Any] = []
        with closing(MedicalBM25Index(path)) as reopened, _trace(db_manager, params) as sql:
            assert await reopened.sync_from_db(db) == 1
            assert len(sql) == 1 and "count(" in sql[0]
            for term in (
                "crc32",
                "length(",
                "t_knowledge_chunk.content",
                "supported_assertions_json",
            ):
                assert term not in sql[0]
            spy.assert_not_called()
            # Verify the actual SQLite plan, not just the absence of text columns.
            connection = await db.connection()
            plan = await connection.exec_driver_sql("EXPLAIN QUERY PLAN " + sql[0], params[0])
            assert any("COVERING INDEX idx_knowledge_chunk_role_updated" in row[3] for row in plan)
            assert reopened.search("SSI")
        with closing(sqlite3.connect(path)) as local, local:
            assert local.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            local.execute("UPDATE index_meta SET value='old' WHERE key='schema_version'")
        for corrupt in (False, True):
            if corrupt:
                path.write_bytes(b"corrupted index")
            with closing(MedicalBM25Index(path)) as restored:
                assert await restored.sync_from_db(db) == 1
                assert restored.search("渗出液")[0][0].content == "术后切口 SSI 渗出液。"


async def test_medical_tokens_and_query_escaping(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    async with db_manager.sessionmaker() as db:
        target = await _upload(
            db, test_settings, "研究", "86.3% 22.2 mmol/L ZFMs 4% LACS 4320倍 pH ROS"
        )
        await _upload(db, test_settings, "对照", "86.4% 22.3 mmol/L 14% 4321倍")
        idx = get_bm25_index()
        for query in ("86.3%", "22.2 mmol/L", "ZFMs", "4% LACS", "4320倍", "pH", "ROS"):
            assert idx.search(query)[0][0].doc_id == target
        for query in ("天文望远镜", "86.5%", '""" * : ( ) NOT OR NEAR'):
            assert idx.search(query) == []


async def test_startup_skips_current_documents(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    async with db_manager.sessionmaker() as db:
        doc_id = await _upload(db, test_settings, "指南", "术后切口需要持续随访。")
        with _trace(db_manager) as sql:
            assert await rebuild_knowledge_assertions(db, only_outdated=True) == 0
        assert (
            len(sql) == 1 and "assertions_version <" in sql[0] and "t_knowledge_chunk" not in sql[0]
        )
        await db.execute(text("UPDATE t_knowledge_chunk SET supported_assertions_json='[]'"))
        await db.commit()
        assert await rebuild_knowledge_assertions(db, only_outdated=True) > 0
        assert (
            await db.scalar(
                select(KnowledgeDoc.assertions_version).where(KnowledgeDoc.id == doc_id)
            )
            == CURRENT_ASSERTIONS_VERSION
        )
        with _trace(db_manager) as sql:
            assert await rebuild_knowledge_assertions(db, only_outdated=True) == 0
        assert len(sql) == 1 and "t_knowledge_chunk" not in sql[0]


async def test_wal_snapshot_and_failed_batch_rollback(
    db_manager: DatabaseManager,
    test_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "wal.db"
    async with db_manager.sessionmaker() as db:
        await _upload(db, test_settings, "指南", "换药")
        with closing(MedicalBM25Index(path)) as index, closing(MedicalBM25Index(path)) as peer:
            await index.sync_from_db(db)
            await db.execute(text("UPDATE t_knowledge_chunk SET content='清创'"))
            await db.commit()
            started = threading.Event()
            resume = threading.Event()

            def broken(body: str) -> list[str]:
                started.set()
                resume.wait(5)
                raise RuntimeError("aborted batch")

            # Prime the query cache before injecting a tokenizer failure.
            assert peer.search("换药")
            with monkeypatch.context() as patch:
                patch.setattr(bm25_index, "tokenize_medical_text", broken)
                task = asyncio.create_task(index.sync_from_db(db))
                try:
                    assert await asyncio.to_thread(started.wait, 3)
                    assert peer.search("换药")
                finally:
                    resume.set()
                with pytest.raises(RuntimeError, match="aborted batch"):
                    await task
            assert index.search("换药")
            await peer.sync_from_db(db)
            assert index.search("清创") and not index.search("换药")


def test_mysql_chunk_timestamp_ddl() -> None:
    # Offline SQL compilation only. No MySQL connection or trigger privileges.
    ddl = str(CreateTable(KnowledgeChunk.__table__).compile(dialect=mysql.dialect()))
    expected = (
        "updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) "
        "ON UPDATE CURRENT_TIMESTAMP(6)"
    )
    assert expected in ddl
