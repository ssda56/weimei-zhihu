"""Migration, durable RAG invalidation, hybrid union and vector repair tests."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from alembic.config import Config
from qdrant_client import QdrantClient
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import KnowledgeChunk, KnowledgeDoc
from app.services.rag import (
    DocumentMetadata,
    bm25_index,
    ingest_document,
    reindex_missing_vectors,
    retrieve_evidence,
    vector_store,
)
from app.services.rag.bm25_index import MedicalBM25Index, get_bm25_index
from app.services.rag.ingestion import rebuild_knowledge_assertions
from app.services.rag.vector_store import LocalQdrantVectorStore

KEYS = {
    "t_patient": "patient_code",
    "t_user": "username",
    "t_wound": "wound_code",
    "t_patch": "patch_sn",
    "t_device": "device_uid",
    "t_knowledge_doc": "file_sha256",
}


def test_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "migration.db"
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_PATH", str(path))
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    try:
        command.upgrade(cfg, "0001_initial_schema")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""INSERT INTO t_knowledge_doc VALUES
                (1,'sha','old','GUIDELINE','LEVEL_2','[]',2025,'','INDEXED',
                 '2025-01-01 00:00:00')""")
        for step in range(2):
            command.upgrade(cfg, "0005_schema_cleanup_rag_metadata")
            with closing(sqlite3.connect(path)) as db, db:
                assert db.execute("""SELECT content_version,updated_at=created_at,
                    vector_status,vector_error,vector_indexed_at FROM t_knowledge_doc
                    WHERE id=1""").fetchone() == (1, 1, "NOT_CONFIGURED", "", None)
                for table, col in KEYS.items():
                    indexes = db.execute(f"PRAGMA index_list({table})").fetchall()
                    assert f"ix_{table}_{col}" not in {r[1] for r in indexes}
                    fields = [
                        r[1]
                        for r in db.execute(f"PRAGMA table_info({table})")
                        if r[3] and r[4] is None and r[1] != "id"
                    ]
                    vals = [f"sample{step}" if f == col else 1 for f in fields]
                    params = ",".join("?" for _ in fields)
                    insert = f"INSERT INTO {table} ({','.join(fields)}) VALUES ({params})"
                    db.execute(insert, vals)
                    with pytest.raises(sqlite3.IntegrityError, match=col):
                        db.execute(insert, vals)
            if step == 0:
                command.downgrade(cfg, "0004_sensor_reading_seq_epoch")
                with closing(sqlite3.connect(path)) as db:
                    for table, col in KEYS.items():
                        assert f"ix_{table}_{col}" in {
                            r[1] for r in db.execute(f"PRAGMA index_list({table})")
                        }
                    assert "vector_status" not in {
                        r[1] for r in db.execute("PRAGMA table_info(t_knowledge_doc)")
                    }
    finally:
        get_settings.cache_clear()


@pytest.fixture
def hybrid(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={
            "embedding_base_url": "https://mock.invalid/v1",
            "embedding_api_key": "offline-test",
            "rerank_api_key": None,
        }
    )


async def upload(
    db: AsyncSession, settings: Settings, body: str, transport: httpx.MockTransport | None = None
) -> Any:
    return await ingest_document(
        db,
        filename="doc.md",
        content_bytes=body.encode(),
        metadata=DocumentMetadata(title="护理", wound_tags=["甲"]),
        settings=settings,
        transport=transport,
    )


async def test_probe_and_workers(
    db_manager: DatabaseManager, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    indexes = [MedicalBM25Index(), MedicalBM25Index()]
    async with db_manager.sessionmaker() as db:
        result = await upload(db, test_settings, "甲类换药流程。")
        assert result.vector_status == "NOT_CONFIGURED"
        doc = await db.get(KnowledgeDoc, result.doc_id)
        chunk = await db.scalar(select(KnowledgeChunk).where(KnowledgeChunk.chunk_role == "CHILD"))
        assert doc and chunk
        for idx in indexes:
            assert await idx.sync_from_db(db) == 1
            assert idx.search("换药")
        queries = []

        def trace(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
            queries.append(statement)

        spy = Mock(wraps=bm25_index.tokenize_medical_text)
        monkeypatch.setattr(bm25_index, "tokenize_medical_text", spy)
        event.listen(db_manager.engine.sync_engine, "before_cursor_execute", trace)
        try:
            for idx in indexes:
                assert await idx.sync_from_db(db) == 1
                assert idx.search("换药")
            assert len(queries) == 2 and all("count(" in q.lower() for q in queries)
            spy.assert_not_called()
        finally:
            event.remove(db_manager.engine.sync_engine, "before_cursor_execute", trace)

        for obj, key, value, attr, expected in [
            (chunk, "content", "乙类清创流程。", "content", "乙类清创流程。"),
            (doc, "title", "指南", "title", "指南"),
            (doc, "wound_tags_json", '["乙"]', "wound_tags", ["乙"]),
            (chunk, "supported_assertions_json", '["复查"]', "supported_assertions", ["复查"]),
        ]:
            old = doc.content_version
            setattr(obj, key, value)
            await db.commit()
            await db.refresh(doc)
            assert doc.content_version > old
            for idx in indexes:
                await idx.sync_from_db(db)
                assert getattr(idx.get_item_by_chunk_id(chunk.id), attr) == expected
            assert indexes[0]._fingerprint == indexes[1]._fingerprint
        assert await rebuild_knowledge_assertions(db) > 0
        for idx in indexes:
            await idx.sync_from_db(db)
            assert idx.get_item_by_chunk_id(chunk.id).supported_assertions != ["复查"]
        await db.execute(
            text("UPDATE t_knowledge_chunk SET content='乙类换药流程。' WHERE chunk_role='CHILD'")
        )
        await db.commit()
        for idx in indexes:
            await idx.sync_from_db(db)
            assert idx.search("换药")[0][0].content == "乙类换药流程。"
        await db.delete(doc)
        await db.commit()
        for idx in indexes:
            assert await idx.sync_from_db(db) == 0
            assert idx.search("换药") == []


async def test_rrf_union_and_stale_dense(
    db_manager: DatabaseManager,
    test_settings: Settings,
    hybrid: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with db_manager.sessionmaker() as db:
        for body in ["换药流程", "换药护理", "术后复查", "病史记录", "清创操作"]:
            await upload(db, test_settings, body)
        rows = (
            await db.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.chunk_role == "CHILD")
                .order_by(KnowledgeChunk.id)
            )
        ).all()
        a, b, c, d, e = [r.id for r in rows]
        index = get_bm25_index()
        snapshots = [index.get_item_by_chunk_id(i) for i in (a, b)]
        monkeypatch.setattr(
            index, "search", Mock(return_value=[(snapshots[0], 2), (snapshots[1], 1)])
        )
        monkeypatch.setattr(index, "sync_from_db", AsyncMock(return_value=5))
        monkeypatch.delitem(index._items_by_id, c)
        doc = await db.get(KnowledgeDoc, rows[3].doc_id)
        assert doc
        doc.status = "FAILED"
        await db.delete(rows[4])
        await db.commit()
        search = AsyncMock(
            return_value=[(c, 0.9), (a, 0.8), (d, 0.7), (e, 0.6), (rows[0].parent_chunk_id, 0.5)]
        )
        monkeypatch.setattr(LocalQdrantVectorStore, "search", search)
        hits = await retrieve_evidence(db, query="换药", settings=hybrid)
        assert {h.chunk_id for h in hits} == {a, b, c}
        assert hits[0].chunk_id == a and hits[0].relevance_score > hits[1].relevance_score
        search.side_effect = RuntimeError("offline")
        assert [h.chunk_id for h in await retrieve_evidence(db, query="换药", settings=hybrid)] == [
            a,
            b,
        ]
        search.side_effect = None
        monkeypatch.setattr(index, "search", Mock(return_value=[]))
        assert [h.chunk_id for h in await retrieve_evidence(db, query="语义", settings=hybrid)] == [
            c,
            a,
        ]


async def test_vector_recovery_and_api(
    db_manager: DatabaseManager,
    test_settings: Settings,
    hybrid: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = QdrantClient(":memory:")
    monkeypatch.setattr(LocalQdrantVectorStore, "_get_client", lambda self: client)

    def recover(request: httpx.Request) -> httpx.Response:
        batch = json.loads(request.content)["input"]
        return httpx.Response(
            200, json={"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(batch))]}
        )

    good = httpx.MockTransport(recover)
    bad = httpx.MockTransport(lambda request: httpx.Response(503))
    body = "换药护理流程。"
    async with db_manager.sessionmaker() as db:
        result = await upload(db, hybrid, body, bad)
        doc = await db.get(KnowledgeDoc, result.doc_id)
        assert doc and doc.status == "INDEXED"
        assert result.vector_status == doc.vector_status == "FAILED"
        assert doc.vector_error and doc.vector_indexed_at is None
        hits = await retrieve_evidence(db, query="换药", settings=test_settings)
        assert hits[0].doc_id == doc.id
        ids = list(await db.scalars(select(KnowledgeChunk.id)))
        restored = await upload(db, hybrid, body, good)
        assert restored.doc_id == doc.id and restored.vector_status == "INDEXED"
        await db.refresh(doc)
        assert doc.vector_indexed_at and not doc.vector_error
        assert list(await db.scalars(select(KnowledgeDoc.id))) == [doc.id]
        assert list(await db.scalars(select(KnowledgeChunk.id))) == ids
        another = await upload(db, test_settings, "术后复查。")
        repaired = await reindex_missing_vectors(db, settings=hybrid, transport=good)
        assert repaired.indexed == repaired.total == 1
        assert (await reindex_missing_vectors(db, settings=hybrid, transport=bad)).total == 0
        assert client.count(hybrid.qdrant_collection).count == 2
        third = await upload(db, test_settings, "清创流程。")

    original = vector_store.embed_texts

    async def offline(texts: list[str], settings: Settings, **kwargs: Any) -> Any:
        return await original(texts, settings, transport=good)

    monkeypatch.setattr(vector_store, "embed_texts", offline)
    app = create_app(settings=hybrid, db=db_manager)
    role = UserRole.PATIENT
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        user_id=1, username="test", full_name="测试", role=role, linked_patient_id=None
    )
    url = "/api/v1/rag/vectors/reindex"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        assert (await api.post(url)).status_code == 403
        role = UserRole.DOCTOR
        assert (await api.post(url, json={"doc_id": another.doc_id})).json()["total"] == 0
        assert (await api.post(url, json={"doc_id": third.doc_id})).json()["indexed"] == 1
        assert (await api.post(url)).json()["total"] == 0
        assert (await api.post(url, json={"force": True})).json()["indexed"] == 3
        docs = (await api.get("/api/v1/rag/documents")).json()
        assert len(docs) == 3 and all(d["vector_status"] == "INDEXED" for d in docs)
    assert client.count(hybrid.qdrant_collection).count == 3
    client.close()
