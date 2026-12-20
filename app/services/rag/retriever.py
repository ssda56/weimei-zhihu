"""Hybrid medical retriever: Dense Qdrant + jieba BM25 -> RRF -> Rerank -> Parent."""

import httpx
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.models import KnowledgeChunk, KnowledgeDoc
from app.services.rag.bm25_index import (
    IndexedChildChunk,
    MedicalBM25Index,
    get_bm25_index,
    indexed_child,
)
from app.services.rag.pubmed_query import links, private_query, translate_retrieval_query
from app.services.rag.schemas import LiteratureEvidence, RetrievalResult
from app.services.rag.vector_store import get_vector_store
from app.services.rag.workers import run_blocking

logger = get_logger(__name__)

MIN_RERANK_CONFIDENCE = 0.1
BM25_SATURATION_K = 2.5


async def _optional_rerank(
    query: str,
    candidates: list[tuple[IndexedChildChunk, float]],
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[tuple[IndexedChildChunk, float]] | None:
    """Optionally call DashScope/OpenAI-compatible `gte-rerank` with refusal threshold filtering."""
    if not (settings.rerank_api_key and settings.rerank_base_url) or not candidates:
        return None

    payload = {
        "model": settings.rerank_model,
        "input": {
            "query": query,
            "documents": [item.content for item, _ in candidates],
        },
        "parameters": {
            "return_documents": False,
            "top_n": len(candidates),
        },
    }
    headers = {
        "Authorization": f"Bearer {settings.rerank_api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=12.0, transport=transport) as client:
            resp = await client.post(settings.rerank_base_url, headers=headers, json=payload)
            resp.raise_for_status()
            body = resp.json()
            results = body.get("output", {}).get("results") or body.get("results") or []
            if not results:
                return None

            effective_threshold = max(MIN_RERANK_CONFIDENCE, settings.rerank_refusal_threshold)
            reranked: list[tuple[IndexedChildChunk, float]] = []
            for entry in results:
                idx = int(entry["index"])
                score = float(entry.get("relevance_score", 0.0))
                if 0 <= idx < len(candidates) and score >= effective_threshold:
                    reranked.append((candidates[idx][0], score))
            reranked.sort(key=lambda x: x[1], reverse=True)
            return reranked
    except Exception as exc:
        logger.warning("rag_rerank_degraded", error_type=type(exc).__name__)
        return None


async def _validated_dense_items(
    session: AsyncSession,
    index: MedicalBM25Index,
    bm25_hits: list[tuple[IndexedChildChunk, float]],
    ids: set[int],
) -> dict[int, IndexedChildChunk]:
    """Validate even cached candidates; load full rows only for snapshot misses."""
    cached = {item.chunk_id: item for item, _ in bm25_hits}
    valid: dict[int, IndexedChildChunk] = {}
    missing = set()

    def lookup() -> dict[int, IndexedChildChunk | None]:
        return {cid: cached.get(cid) or index.get_item_by_chunk_id(cid) for cid in ids}

    for cid, item in (await run_blocking(lookup)).items():
        if item is None:
            missing.add(cid)
        else:
            cached[cid] = item

    c, d = KnowledgeChunk, KnowledgeDoc
    eligible = (c.chunk_role == "CHILD", d.status == "INDEXED", d.is_deleted.is_(False))
    if ids - missing:
        rows = await session.execute(
            select(c.id, c.doc_id)
            .join(d, c.doc_id == d.id)
            .where(*eligible, c.id.in_(ids - missing))
        )
        valid = {cid: cached[cid] for cid, doc_id in rows if cached[cid].doc_id == doc_id}
    if missing:
        rows_full = await session.execute(
            select(c, d)
            .join(d, c.doc_id == d.id)
            .where(*eligible, c.id.in_(missing))
            .execution_options(populate_existing=True)
        )
        valid.update({chunk.id: indexed_child(chunk, doc) for chunk, doc in rows_full})
    return valid


def _rrf_fuse(
    bm25_hits: list[tuple[IndexedChildChunk, float]],
    dense_hits: list[tuple[int, float]],
    *,
    dense_items: dict[int, IndexedChildChunk],
    rrf_k: int = 60,
) -> list[tuple[IndexedChildChunk, float]]:
    """Reciprocal Rank Fusion (RRF) combining BM25 and Dense vector candidate lists."""
    item_by_id: dict[int, IndexedChildChunk] = {item.chunk_id: item for item, _ in bm25_hits}
    scores: dict[int, float] = {}

    for rank, (item, _score) in enumerate(bm25_hits, start=1):
        scores[item.chunk_id] = scores.get(item.chunk_id, 0.0) + 1.0 / (rrf_k + rank)

    for rank, (chunk_id, dense_score) in enumerate(dense_hits, start=1):
        if dense_score <= 0.0:
            continue
        dense_item = dense_items.get(chunk_id)
        if dense_item is not None:
            item_by_id[chunk_id] = dense_item
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (rrf_k + rank)

    fused = [(item_by_id[cid], score) for cid, score in scores.items() if cid in item_by_id]
    fused.sort(key=lambda pair: pair[1], reverse=True)
    return fused


def _normalize_relevance_score(
    raw_score: float,
    *,
    retrieval_mode: str,
    rrf_k: int,
) -> float:
    """Map raw retrieval scores onto an absolute (0..1] scale without inflating weak hits."""
    if raw_score <= 0.0:
        return 0.0
    if "rerank" in retrieval_mode:
        return round(min(1.0, max(0.0, raw_score)), 4)
    if retrieval_mode == "hybrid_rrf":
        max_rrf = 2.0 / (rrf_k + 1)
        return round(min(0.99, raw_score / max_rrf), 4)
    # Absolute monotonic saturation for BM25: weak hits stay low, multi-term hits approach 0.99
    return round(min(0.99, raw_score / (raw_score + BM25_SATURATION_K)), 4)


async def retrieve_evidence(
    session: AsyncSession,
    *,
    query: str,
    wound_type: str | None = None,
    top_k: int = 5,
    settings: Settings | None = None,
    mode_override: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[LiteratureEvidence]:
    result = await retrieve_evidence_detailed(
        session,
        query=query,
        wound_type=wound_type,
        top_k=top_k,
        settings=settings,
        mode_override=mode_override,
        transport=transport,
    )
    return result.hits


async def retrieve_evidence_detailed(
    session: AsyncSession,
    *,
    query: str,
    wound_type: str | None = None,
    top_k: int = 5,
    settings: Settings | None = None,
    mode_override: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> RetrievalResult:
    active_settings = settings or get_settings()
    plan = await translate_retrieval_query(query, active_settings, transport=transport)
    result = RetrievalResult(
        original_query=query,
        translated_query=plan.english_query,
        translation_source=plan.translation_source,
        cross_lingual=plan.cross_lingual,
    )
    queries = [query]
    if plan.english_query and plan.english_query != query:
        queries.append(plan.english_query)
    bm25 = get_bm25_index(active_settings)
    # A repeatable-read snapshot from the FTS probe would hide a deletion
    # committed during rerank. Only configure fresh API/AI read transactions.
    if not session.in_transaction() and session.get_bind().dialect.name == "mysql":
        await session.connection(execution_options={"isolation_level": "READ COMMITTED"})
    total_chunks = await bm25.sync_from_db(session)
    if total_chunks == 0 or not query.strip():
        return result

    candidate_k = min(max(top_k * 3, 12), 40)
    result.recall_sources.append("BM25")
    best: dict[int, tuple[IndexedChildChunk, float]] = {}
    for text in queries:
        for item, score in await run_blocking(
            bm25.search, text, wound_type=wound_type, top_k=candidate_k
        ):
            if item.chunk_id not in best or score > best[item.chunk_id][1]:
                best[item.chunk_id] = (item, score)
    bm25_hits = sorted(best.values(), key=lambda pair: pair[1], reverse=True)[:candidate_k]

    use_hybrid = (
        not private_query(query)
        and active_settings.rag_hybrid_enabled
        and (mode_override is None or mode_override.upper() != "BM25_ONLY")
    )
    dense_hits: list[tuple[int, float]] = []
    if use_hybrid:
        try:
            vector_store = get_vector_store(active_settings)
            result.recall_sources.append("Dense")
            dense_hits = await vector_store.search_many(
                queries, top_k=candidate_k, transport=transport
            )
        except Exception as exc:
            logger.warning("dense_search_unavailable", error_type=type(exc).__name__)
    # Validate both channels together after the potentially slow embedding request.
    ids = {cid for cid, _ in dense_hits} | {item.chunk_id for item, _ in bm25_hits}
    if not ids:
        return result
    valid = await _validated_dense_items(session, bm25, bm25_hits, ids)
    ranked_candidates = [(item, score) for item, score in bm25_hits if item.chunk_id in valid]
    if use_hybrid:
        dense_hits = [(cid, score) for cid, score in dense_hits if cid in valid and score > 0]
        if dense_hits:
            ranked_candidates = _rrf_fuse(
                ranked_candidates, dense_hits, dense_items=valid, rrf_k=active_settings.rrf_k
            )
            result.mode = "hybrid_rrf"

        if ranked_candidates:
            if active_settings.rerank_api_key and active_settings.rerank_base_url:
                result.recall_sources.append("Rerank")
            reranked = await _optional_rerank(
                f"{query} ({queries[1]})" if len(queries) > 1 else query,
                ranked_candidates[: min(max(top_k * 2, 8), 16)],
                active_settings,
                transport=transport,
            )
            if reranked is not None:
                ranked_candidates = reranked
                result.mode = "hybrid_rrf_rerank" if result.mode == "hybrid_rrf" else "bm25_rerank"

    if not ranked_candidates:
        return result

    selected = ranked_candidates[:top_k]

    # Recheck live children after rerank. A parent from another document
    # must never supply context, even if a stale parent id was cached.
    c, d, parent = KnowledgeChunk, KnowledgeDoc, aliased(KnowledgeChunk)
    rows = await session.execute(
        select(c.id, c.doc_id, parent.content)
        .select_from(c)
        .join(d, c.doc_id == d.id)
        .outerjoin(
            parent,
            and_(
                parent.id == c.parent_chunk_id,
                parent.doc_id == c.doc_id,
                parent.chunk_role == "PARENT",
            ),
        )
        .where(
            c.id.in_([item.chunk_id for item, _ in selected]),
            c.chunk_role == "CHILD",
            d.status == "INDEXED",
            d.is_deleted.is_(False),
        )
    )
    contexts = {(cid, doc_id): body for cid, doc_id, body in rows}
    selected = [
        (item, score) for item, score in selected if (item.chunk_id, item.doc_id) in contexts
    ]
    evidences: list[LiteratureEvidence] = []
    for citation_id, (item, raw_score) in enumerate(selected, start=1):
        norm_score = _normalize_relevance_score(
            raw_score,
            retrieval_mode=result.mode,
            rrf_k=active_settings.rrf_k,
        )
        evidences.append(
            LiteratureEvidence(
                citation_id=citation_id,
                doc_id=item.doc_id,
                chunk_id=item.chunk_id,
                title=item.title,
                title_zh=item.title_zh,
                collection_name=item.collection_name,
                source_type=item.source_type,
                evidence_level=item.evidence_level,
                year=item.year,
                section_title=item.section_title,
                page_ref=item.page_ref,
                doi_or_ref=item.doi_or_ref,
                source_origin=item.source_origin,
                pmid=item.pmid,
                pmcid=item.pmcid,
                doi_normalized=item.doi_normalized,
                content_scope=item.content_scope,
                journal=item.journal,
                authors=item.authors,
                publication_types=item.publication_types,
                **links(item.pmid, item.pmcid, item.doi_normalized),
                excerpt=item.content,
                parent_context=contexts[item.chunk_id, item.doc_id] or item.content,
                supported_assertions=item.supported_assertions,
                relevance_score=norm_score,
                retrieval_mode=result.mode,
            )
        )

    result.hits = evidences
    return result
