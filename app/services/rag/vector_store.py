"""Embedded Qdrant vector store & OpenAI-compatible Embedding client with graceful degradation."""

from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)


async def embed_texts(
    texts: list[str],
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]] | None:
    """Call OpenAI-compatible `/embeddings` API; returns None on missing key or network error."""
    if not settings.rag_hybrid_enabled or not texts:
        return None

    url = f"{settings.embedding_base_url}/embeddings"
    headers = {
        "Authorization": f"Bearer {settings.embedding_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.embedding_model,
        "input": texts,
    }
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            transport=transport,
        ) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            body = resp.json()
            data = body.get("data", [])
            vectors = [item["embedding"] for item in sorted(data, key=lambda x: x.get("index", 0))]
            if len(vectors) != len(texts):
                return None
            return [[float(v) for v in vec] for vec in vectors]
    except Exception as exc:
        logger.warning("rag_embedding_degraded_to_bm25", error=str(exc))
        return None


class LocalQdrantVectorStore:
    """Thin wrapper around embedded Qdrant; degrades gracefully if unavailable or unconfigured."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any | None = None
        self._disabled = False
        self.last_error = ""

    def _get_client(self) -> Any | None:
        if self._disabled or not self._settings.rag_hybrid_enabled:
            return None
        if self._client is not None:
            return self._client
        try:
            from qdrant_client import QdrantClient

            if self._settings.app_env == "test":
                self._client = QdrantClient(":memory:")
            else:
                self._settings.qdrant_local_path.mkdir(parents=True, exist_ok=True)
                self._client = QdrantClient(path=str(self._settings.qdrant_local_path))
            return self._client
        except Exception as exc:
            logger.warning("qdrant_init_failed_falling_back", error=str(exc))
            self._disabled = True
            return None

    def _ensure_collection(self, client: Any, dim: int) -> None:
        from qdrant_client.models import Distance, VectorParams

        name = self._settings.qdrant_collection
        if not client.collection_exists(name):
            client.create_collection(
                collection_name=name,
                vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
            )

    async def upsert_chunks(
        self,
        chunk_records: list[tuple[int, int, str]],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> bool:
        """Embed and upsert `(chunk_id, doc_id, text)` tuples into local embedded Qdrant."""
        self.last_error = ""
        client = self._get_client()
        if client is None or not chunk_records:
            self.last_error = "向量存储不可用或没有分块"
            return False

        texts = [rec[2] for rec in chunk_records]
        vectors = await embed_texts(texts, self._settings, transport=transport)
        if not vectors:
            self.last_error = "向量生成服务不可用或返回数据无效"
            return False

        try:
            from qdrant_client.models import PointStruct

            self._ensure_collection(client, len(vectors[0]))
            points = [
                PointStruct(
                    id=chunk_id,
                    vector=vec,
                    payload={"chunk_id": chunk_id, "doc_id": doc_id},
                )
                for (chunk_id, doc_id, _text), vec in zip(chunk_records, vectors, strict=True)
            ]
            client.upsert(collection_name=self._settings.qdrant_collection, points=points)
            return True
        except Exception as exc:
            self.last_error = f"向量写入失败（{type(exc).__name__}）"
            logger.warning("qdrant_upsert_failed", error=self.last_error)
            return False

    async def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> list[tuple[int, float]]:
        """Embed query and search Qdrant; returns `(chunk_id, cosine_score)` or empty list."""
        client = self._get_client()
        if client is None:
            return []

        vectors = await embed_texts([query], self._settings, transport=transport)
        if not vectors:
            return []

        try:
            name = self._settings.qdrant_collection
            if not client.collection_exists(name):
                return []
            response = client.query_points(
                collection_name=name,
                query=vectors[0],
                limit=top_k,
            )
            hits: list[tuple[int, float]] = []
            for point in response.points:
                payload = point.payload or {}
                cid = int(payload.get("chunk_id", point.id))
                hits.append((cid, float(point.score)))
            return hits
        except Exception as exc:
            logger.warning("qdrant_search_failed_degrading_bm25", error=str(exc))
            return []
