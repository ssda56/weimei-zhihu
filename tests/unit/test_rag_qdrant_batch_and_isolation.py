"""Real SQLite + embedded Qdrant, with offline HTTP transports only."""

import asyncio
import json
import threading
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient
from qdrant_client.models import ScalarType
from sqlalchemy import event, select

from app.api.deps import get_current_user
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import KnowledgeChunk, KnowledgeDoc
from app.services.rag import DocumentMetadata, ingest_document, ingestion, vector_store
from app.services.rag.jobs import RagJobs
from app.services.rag.vector_store import close_vector_stores, embed_texts, get_vector_store


@pytest.fixture
def hybrid(test_settings: Settings) -> Iterator[Settings]:
    close_vector_stores()
    yield test_settings.model_copy(
        update={
            "embedding_api_key": "offline",
            "embedding_base_url": "https://mock.invalid/v1",
            "embedding_max_retries": 0,
        }
    )
    close_vector_stores()


def _data(request: httpx.Request) -> list[str]:
    return json.loads(request.content)["input"]


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": [
                {"index": i, "embedding": [float(len(text)), 1.0]}
                for i, text in reversed(list(enumerate(_data(request))))
            ]
        },
    )


async def test_reuse_and_remote_options(hybrid: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    import qdrant_client

    constructor = Mock(wraps=QdrantClient)
    monkeypatch.setattr(qdrant_client, "QdrantClient", constructor)
    store = get_vector_store(hybrid)
    transport = httpx.MockTransport(_ok)
    assert await store.upsert_chunks([(1, 1, "换药")], transport=transport)
    assert store is get_vector_store(hybrid.model_copy())
    for _ in range(2):
        assert (await store.search("换药", transport=transport))[0][0] == 1
    client = store._get_client()
    closed = Mock(wraps=client.close)
    monkeypatch.setattr(client, "close", closed)
    assert constructor.call_count == 1
    close_vector_stores()
    closed.assert_called_once()
    assert get_vector_store(hybrid) is not store
    remote = Mock()
    remote.collection_exists.return_value = False
    server = hybrid.model_copy(update={"qdrant_url": "http://127.0.0.1:6333"})
    get_vector_store(server)._ensure_collection(remote, 128)
    opts = remote.create_collection.call_args.kwargs
    assert opts["vectors_config"].size == 128 and opts["vectors_config"].on_disk
    assert opts["hnsw_config"].on_disk
    scalar = opts["quantization_config"].scalar
    assert scalar.type == ScalarType.INT8 and scalar.always_ram
    with pytest.raises(ValidationError):
        Settings(qdrant_url="ftp://server")
    assert Settings(qdrant_url="  ").qdrant_url is None


async def test_embedding_limits_and_order(hybrid: Settings) -> None:
    settings = hybrid.model_copy(update={"embedding_batch_size": 2, "embedding_max_batch_chars": 5})
    groups = []
    peak = active = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal peak, active
        groups.append(_data(request))
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.005)
        active -= 1
        return _ok(request)

    texts = ["aa", "bbb", "cccc", "dd", "e", "f"]
    result = await embed_texts(texts, settings, transport=httpx.MockTransport(handler))
    assert result == [[len(t), 1] for t in texts]
    assert peak == 2
    assert groups == [["aa", "bbb"], ["cccc"], ["dd", "e"], ["f"]]


@pytest.mark.parametrize("code", [429, 503, 400, 401])
async def test_retry_policy(code: int, hybrid: Settings) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(code) if calls < 3 else _ok(request)

    settings = hybrid.model_copy(update={"embedding_max_retries": 3})
    result = await embed_texts(["abc"], settings, transport=httpx.MockTransport(handler))
    if code in (429, 503):
        assert result == [[3, 1]] and calls == 3
    else:
        assert result is None and calls == 1


async def test_checkpoint_bulk_sql_and_short_transactions(
    db_manager: DatabaseManager, hybrid: Settings
) -> None:
    requests: list[list[str]] = []
    inserts = []

    def trace(conn: Any, cursor: Any, sql: str, params: Any, ctx: Any, many: bool) -> None:
        if sql.lower().startswith("insert into t_knowledge_chunk"):
            inserts.append((many, len(params)))

    async with db_manager.sessionmaker() as db:
        transactions = []

        def handler(request: httpx.Request) -> httpx.Response:
            transactions.append(db.in_transaction())
            requests.append(_data(request))
            if len(requests) == 2:
                return httpx.Response(503, text="sensitive payload")
            return _ok(request)

        body = "\n".join(f"# 第{i}节\n换药操作 {i} 观察记录。" for i in range(71)).encode()

        async def upload() -> Any:
            return await ingest_document(
                db,
                filename="paper.md",
                content_bytes=body,
                metadata=DocumentMetadata(title="护理"),
                settings=hybrid,
                transport=httpx.MockTransport(handler),
            )

        event.listen(db_manager.engine.sync_engine, "before_cursor_execute", trace)
        try:
            first = await upload()
        finally:
            event.remove(db_manager.engine.sync_engine, "before_cursor_execute", trace)
        assert inserts == [(True, 71), (True, 71)]
        assert first.child_chunks == 71 and first.vector_status == "FAILED"
        doc = await db.get(KnowledgeDoc, first.doc_id)
        assert doc and doc.status == "INDEXED" and "32/71" in doc.vector_error
        assert "sensitive" not in doc.vector_error
        ids = list(
            await db.scalars(
                select(KnowledgeChunk.id)
                .where(KnowledgeChunk.chunk_role == "CHILD")
                .order_by(KnowledgeChunk.id)
            )
        )
        store = get_vector_store(hybrid)
        assert await store.get_existing_chunk_ids(ids) == set(ids[:32])
        progress = await ingestion.document_progress(db, doc.id, hybrid)
        assert progress and progress.processed_chunks == 32 and progress.stage == "FAILED"
        restored = await upload()
        assert restored.deduplicated and restored.vector_status == "INDEXED"
        assert [len(batch) for batch in requests] == [32, 32, 32, 7]
        assert requests[1] == requests[2] and set(requests[0]).isdisjoint(requests[2] + requests[3])
        assert await store.get_existing_chunk_ids(ids) == set(ids)
        await ingestion.reindex_missing_vectors(
            db, settings=hybrid, force=True, transport=httpx.MockTransport(handler)
        )
        assert [len(batch) for batch in requests[4:]] == [32, 32, 7]
        assert not any(transactions)


async def test_jobs_rbac_and_event_loop(
    db_manager: DatabaseManager, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = test_settings.model_copy(update={"rag_max_upload_bytes": 100})
    app = create_app(settings, db_manager)
    role = UserRole.DOCTOR
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        user_id=1, username="test", full_name="测试", role=role, linked_patient_id=None
    )
    started = threading.Event()
    release = threading.Event()
    original = ingestion.extract_text_from_bytes
    workers = []

    def slow(name: str, body: bytes) -> str:
        workers.append(threading.current_thread().name)
        started.set()
        if not release.wait(3):
            raise RuntimeError("event loop stalled")
        return original(name, body)

    monkeypatch.setattr(ingestion, "extract_text_from_bytes", slow)
    url = "/api/v1/rag/documents"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        assert (await api.post(url, files={"file": ("file.md", b"x" * 101)})).status_code == 413
        try:
            response = await api.post(
                url, files={"file": ("file.md", b"wound care")}, data={"async_mode": "true"}
            )
            assert response.status_code == 202 and response.json()["stage"] == "QUEUED"
            job_url = "/api/v1/rag/jobs/" + response.json()["job_id"]
            assert await asyncio.to_thread(started.wait, 1)
            assert (await asyncio.wait_for(api.get(job_url), 0.5)).json()["stage"] == "PARSING"
            assert workers[0].startswith("rag")
        finally:
            release.set()
        for _ in range(200):
            state = (await api.get(job_url)).json()
            if state["stage"] in ("COMPLETED", "FAILED"):
                break
            await asyncio.sleep(0.01)
        assert state["stage"] == "COMPLETED" and state["progress_pct"] == 100
        detail_url = f"{url}/{state['doc_id']}/progress"
        detail = await api.get(detail_url)
        assert detail.status_code == 200 and detail.json()["total_chunks"] == 1
        assert detail.json()["vector_status"] == "NOT_CONFIGURED"
        role = UserRole.PATIENT
        for endpoint in (job_url, detail_url):
            assert (await api.get(endpoint)).status_code == 403
        assert (
            await api.post(url + "?async_mode=true", files={"file": ("file.md", b"x")})
        ).status_code == 403
    await app.state.rag_jobs.close()


async def test_concurrent_dedup_and_background_repair(
    db_manager: DatabaseManager,
    test_settings: Settings,
    hybrid: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def upload(body: bytes) -> Any:
        async with db_manager.sessionmaker() as db:
            return await ingest_document(
                db,
                filename="demo.txt",
                content_bytes=body,
                metadata=DocumentMetadata(title="护理"),
                settings=test_settings,
            )

    one, duplicate = await asyncio.gather(upload(b"first"), upload(b"first"))
    assert one.doc_id == duplicate.doc_id
    assert one.deduplicated != duplicate.deduplicated
    second = await upload(b"second")
    assert second.doc_id != one.doc_id
    started = asyncio.Event()
    resume = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await resume.wait()
        return _ok(request)

    async def offline(texts: list[str], settings: Settings, **kwargs: Any) -> Any:
        return await embed_texts(texts, settings, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(vector_store, "embed_texts", offline)
    app = create_app(hybrid, db_manager)
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        user_id=1, username="doctor", full_name="测试", role=UserRole.DOCTOR, linked_patient_id=None
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        response = await api.post("/api/v1/rag/vectors/reindex", json={"async_mode": True})
        assert response.status_code == 202
        path = "/api/v1/rag/jobs/" + response.json()["job_id"]
        try:
            await asyncio.wait_for(started.wait(), 2)
            state = (await api.get(path)).json()
            assert state["total_chunks"] == 2 and state["stage"] == "EMBEDDING"
            doc = (await api.get(f"/api/v1/rag/documents/{one.doc_id}/progress")).json()
            assert doc["total_chunks"] == 1 and doc["vector_status"] == "PENDING"
        finally:
            resume.set()
        for _ in range(100):
            state = (await api.get(path)).json()
            if state["stage"] == "COMPLETED":
                break
            await asyncio.sleep(0.01)
        assert state["processed_chunks"] == 2 and state["progress_pct"] == 100
    await app.state.rag_jobs.close()


async def test_bounded_queue_and_shutdown() -> None:
    jobs = RagJobs()
    active = 0

    async def blocked(job: Any) -> None:
        nonlocal active
        active += 1
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    for _ in range(8):
        jobs.submit(blocked)
    with pytest.raises(asyncio.QueueFull):
        jobs.submit(blocked)
    await asyncio.sleep(0)
    assert active == 2
    await jobs.close()
    assert active == 0
    assert not any(t.get_name().startswith("rag-") for t in asyncio.all_tasks())


async def test_timeout_retry_and_qdrant_unavailable(
    hybrid: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("upstream timeout")
        return _ok(request)

    settings = hybrid.model_copy(update={"embedding_max_retries": 1})
    transport = httpx.MockTransport(handler)
    assert await embed_texts(["abc"], settings, transport=transport) == [[3, 1]]
    assert attempts == 2
    store = get_vector_store(settings)
    monkeypatch.setattr(store, "_get_client", Mock(side_effect=RuntimeError("private detail")))
    assert await store.search("abc", transport=transport) == []
    assert not await store.upsert_chunks([(1, 1, "abc")], transport=transport)
    assert store.last_error and "private detail" not in store.last_error
