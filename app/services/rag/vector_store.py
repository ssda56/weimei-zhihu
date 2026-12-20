"""Batched embeddings and process-local embedded or server Qdrant clients."""

import asyncio
import math
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, TypeVar

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.services.rag.workers import run_blocking

logger = get_logger(__name__)
T = TypeVar("T")
_error = ContextVar("embedding_error", default="")
_shared: ContextVar[tuple[httpx.AsyncClient, httpx.AsyncBaseTransport | None] | None] = ContextVar(
    "embedding_client", default=None
)


@asynccontextmanager
async def _client(transport: httpx.AsyncBaseTransport | None) -> AsyncIterator[httpx.AsyncClient]:
    current = _shared.get()
    if current and current[1] is transport:
        yield current[0]
        return
    async with httpx.AsyncClient(timeout=15, transport=transport) as client:
        token = _shared.set((client, transport))
        try:
            yield client
        finally:
            _shared.reset(token)


def _batches(texts: list[str], settings: Settings) -> Iterator[slice]:
    start = chars = 0
    for i, text in enumerate(texts):
        if len(text) > settings.embedding_max_batch_chars:
            raise ValueError("Chunk exceeds embedding character budget")
        if (
            i - start >= settings.embedding_batch_size
            or chars + len(text) > settings.embedding_max_batch_chars
        ):
            yield slice(start, i)
            start, chars = i, 0
        chars += len(text)
    if start < len(texts):
        yield slice(start, len(texts))


@lru_cache(maxsize=8)
def _limit(loop: asyncio.AbstractEventLoop, size: int) -> asyncio.Semaphore:
    return asyncio.Semaphore(size)


async def _request(
    client: httpx.AsyncClient, texts: list[str], settings: Settings
) -> list[list[float]]:
    limit = _limit(asyncio.get_running_loop(), settings.embedding_max_concurrency)
    for attempt in range(settings.embedding_max_retries + 1):
        try:
            async with limit:
                resp = await client.post(
                    f"{settings.embedding_base_url}/embeddings",
                    headers={"Authorization": f"Bearer {settings.embedding_api_key}"},
                    json={"model": settings.embedding_model, "input": texts},
                )
            resp.raise_for_status()
            data = resp.json()["data"]
            if len(data) != len(texts):
                raise ValueError("Invalid count")
            indexed = sorted(
                (int(item.get("index", i)), item["embedding"]) for i, item in enumerate(data)
            )
            vectors = []
            for pos, (idx, values) in enumerate(indexed):
                vec = [float(x) for x in values]
                if idx != pos or not vec or not all(map(math.isfinite, vec)):
                    raise ValueError("Invalid embedding")
                vectors.append(vec)
            return vectors
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if (status != 429 and status < 500) or attempt == settings.embedding_max_retries:
                raise
        except httpx.TransportError:
            if attempt == settings.embedding_max_retries:
                raise
        await asyncio.sleep(0 if settings.app_env == "test" else min(8, 0.25 * 2**attempt))
    raise RuntimeError("Embedding retry budget exhausted")


async def embed_texts(
    texts: list[str], settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[list[float]] | None:
    """Bound both the number of scheduled requests and the aggregate in-flight count."""
    _error.set("")
    if not settings.rag_hybrid_enabled or not texts:
        return None
    try:
        batches = list(_batches(texts, settings))
        size = settings.embedding_max_concurrency
        result: list[list[float]] = []
        async with _client(transport) as client:
            for offset in range(0, len(batches), size):
                group = await asyncio.gather(
                    *(
                        _request(client, texts[part], settings)
                        for part in batches[offset : offset + size]
                    ),
                    return_exceptions=True,
                )
                for batch in group:
                    if isinstance(batch, BaseException):
                        raise batch
                    result.extend(batch)
        if any(len(v) != len(result[0]) for v in result):
            raise ValueError("Inconsistent dimensions")
        return result
    except Exception as exc:
        reason = (
            f"HTTP {exc.response.status_code}"
            if isinstance(exc, httpx.HTTPStatusError)
            else type(exc).__name__
        )
        _error.set(f"向量生成失败（{reason}）")
        logger.warning("rag_embedding_degraded_to_bm25", reason=reason)
        return None


_lock = threading.RLock()
_store_lock = threading.Lock()
_clients: dict[tuple[Any, ...], Any] = {}
_stores: dict[tuple[Any, ...], "LocalQdrantVectorStore"] = {}


def _endpoint(s: Settings) -> tuple[Any, ...]:
    if s.qdrant_url:
        return ("server", s.qdrant_url, s.qdrant_api_key)
    return (s.app_env == "test", s.qdrant_local_path.resolve())


def get_vector_store(settings: Settings) -> "LocalQdrantVectorStore":
    key = (
        _endpoint(settings),
        settings.qdrant_collection,
        settings.qdrant_on_disk,
        settings.qdrant_quantization_enabled,
        settings.embedding_base_url,
        settings.embedding_api_key,
        settings.embedding_model,
        settings.embedding_batch_size,
        settings.embedding_max_batch_chars,
        settings.embedding_max_concurrency,
        settings.embedding_max_retries,
        settings.app_env,
    )
    with _store_lock:
        if key not in _stores:
            _stores[key] = LocalQdrantVectorStore(settings)
        return _stores[key]


def close_vector_stores() -> None:
    with _lock:
        for client in _clients.values():
            try:
                client.close()
            except Exception as exc:
                logger.warning("qdrant_close_failed", reason=type(exc).__name__)
        _clients.clear()
    with _store_lock:
        _stores.clear()
    _limit.cache_clear()


class LocalQdrantVectorStore:
    """Keep the public local-store interface for both deployment modes."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._name = settings.qdrant_collection
        self._last_error = ContextVar("vector_error", default="")

    @property
    def last_error(self) -> str:
        return self._last_error.get()

    def _get_client(self) -> Any:
        from qdrant_client import QdrantClient

        s = self._settings
        key = _endpoint(s)
        with _lock:
            if key not in _clients:
                if s.qdrant_url:
                    client = QdrantClient(url=s.qdrant_url, api_key=s.qdrant_api_key, timeout=15)
                elif s.app_env == "test":
                    client = QdrantClient(":memory:")
                else:
                    s.qdrant_local_path.mkdir(parents=True, exist_ok=True)
                    client = QdrantClient(path=str(s.qdrant_local_path))
                _clients[key] = client
            return _clients[key]

    def _call(self, fn: Callable[[Any], T]) -> T:
        with nullcontext() if self._settings.qdrant_url else _local_io:
            return fn(self._get_client())

    def _ensure_collection(self, client: Any, dim: int) -> None:
        from qdrant_client import models as m

        if client.collection_exists(self._name):
            return
        s = self._settings
        params = m.VectorParams(size=dim, distance=m.Distance.COSINE)
        options: dict[str, Any] = {}
        if s.qdrant_url:
            params.on_disk = s.qdrant_on_disk
            options["hnsw_config"] = m.HnswConfigDiff(on_disk=s.qdrant_on_disk)
            if s.qdrant_quantization_enabled:
                options["quantization_config"] = m.ScalarQuantization(
                    scalar=m.ScalarQuantizationConfig(type=m.ScalarType.INT8, always_ram=True)
                )
        try:
            client.create_collection(collection_name=self._name, vectors_config=params, **options)
        except Exception:
            if not client.collection_exists(self._name):
                raise

    async def get_existing_chunk_ids(self, chunk_ids: list[int]) -> set[int]:
        def retrieve(client: Any) -> set[int]:
            found: set[int] = set()
            if client.collection_exists(self._name):
                for i in range(0, len(chunk_ids), 256):
                    points = client.retrieve(
                        collection_name=self._name,
                        ids=chunk_ids[i : i + 256],
                        with_vectors=False,
                        with_payload=False,
                    )
                    found.update(int(p.id) for p in points)
            return found

        return await run_blocking(self._call, retrieve) if chunk_ids else set()

    def _write(self, records: list[tuple[int, int, str]], vectors: list[list[float]]) -> None:
        from qdrant_client.models import PointStruct

        points = [
            PointStruct(id=cid, vector=v, payload={"chunk_id": cid, "doc_id": doc})
            for (cid, doc, _), v in zip(records, vectors, strict=True)
        ]

        def upsert(client: Any) -> None:
            self._ensure_collection(client, len(vectors[0]))
            client.upsert(collection_name=self._name, points=points, wait=True)

        self._call(upsert)

    async def delete_document_vectors(
        self, doc_id: int, chunk_ids: list[int] | None = None
    ) -> bool:
        self._last_error.set("")
        if not self._settings.rag_hybrid_enabled:
            return True

        def remove(client: Any) -> None:
            from qdrant_client import models as m

            if not client.collection_exists(self._name):
                return
            selector = (
                m.PointIdsList(points=[*chunk_ids])
                if chunk_ids
                else m.FilterSelector(
                    filter=m.Filter(
                        must=[m.FieldCondition(key="doc_id", match=m.MatchValue(value=doc_id))]
                    )
                )
            )
            client.delete(collection_name=self._name, points_selector=selector, wait=True)

        try:
            await run_blocking(self._call, remove)
            return True
        except Exception as exc:
            self._last_error.set(f"向量清理失败（{type(exc).__name__}）")
            return False

    async def upsert_chunks(
        self,
        chunk_records: list[tuple[int, int, str]],
        *,
        title_zh: str = "",
        force: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        cancelled: Callable[[], bool] = lambda: False,
        progress: Callable[[int], None] | None = None,
    ) -> bool:
        self._last_error.set("")
        if cancelled() or not chunk_records or not self._settings.rag_hybrid_enabled:
            self._last_error.set("未配置向量服务或没有分块")
            return False
        try:
            existing = (
                set() if force else await self.get_existing_chunk_ids([r[0] for r in chunk_records])
            )
            missing = [r for r in chunk_records if r[0] not in existing]
            done = len(chunk_records) - len(missing)
            if progress:
                progress(done)
            # Prefix only the embedding input. Keep stored chunks and citations verbatim.
            texts = [f"{title_zh}\n{r[2]}" if title_zh else r[2] for r in missing]
            async with _client(transport):
                for part in _batches(texts, self._settings):
                    if cancelled():
                        return False
                    vectors = await embed_texts(texts[part], self._settings, transport=transport)
                    if not vectors:
                        self._last_error.set(_error.get() or "向量生成失败")
                        return False
                    if cancelled():
                        return False
                    await run_blocking(self._write, missing[part], vectors)
                    done += len(vectors)
                    if progress:
                        progress(done)
            return True
        except Exception as exc:
            self._last_error.set(f"向量索引失败（{type(exc).__name__}）")
            return False

    async def search_many(
        self,
        queries: list[str],
        *,
        top_k: int = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> list[tuple[int, float]]:
        unique = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
        if not unique:
            return []
        return await self.search(unique, top_k=top_k, transport=transport)

    async def search(
        self,
        query: str | list[str],
        *,
        top_k: int = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> list[tuple[int, float]]:
        if not self._settings.rag_hybrid_enabled:
            return []
        try:
            vectors = await embed_texts(
                [query] if isinstance(query, str) else query, self._settings, transport=transport
            )
            if not vectors:
                return []

            def query_points(client: Any) -> list[tuple[int, float]]:
                if not client.collection_exists(self._name):
                    return []
                scores: dict[int, float] = {}
                for vector in vectors or []:
                    points = client.query_points(
                        collection_name=self._name, query=vector, limit=top_k
                    )
                    for point in points.points:
                        key = int((point.payload or {}).get("chunk_id", point.id))
                        scores[key] = max(scores.get(key, float("-inf")), float(point.score))
                return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)[:top_k]

            return await run_blocking(self._call, query_points)
        except Exception as exc:
            logger.warning("qdrant_search_failed_degrading_bm25", reason=type(exc).__name__)
            return []


_local_io = threading.RLock()
