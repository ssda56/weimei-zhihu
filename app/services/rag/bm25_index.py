"""Offline Chinese medical BM25 index using `jieba` + `rank-bm25`."""

import json
import re
from dataclasses import dataclass

import jieba
from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeChunk, KnowledgeDoc

# Register specialized nanozyme & wound-care vocabulary so jieba keeps terms intact.
MEDICAL_DOMAIN_TERMS: tuple[str, ...] = (
    "ZFMs",
    "LACS",
    "MXene",
    "POD",
    "SOD",
    "MRSA",
    "ESBL",
    "ROS",
    "VEGF",
    "IWGDF",
    "SSI",
    "Parylene",
    "AD5940",
    "TMUX1108",
    "纳米酶",
    "三响应",
    "接枝率",
    "活性氧",
    "氧化应激",
    "糖尿病足",
    "压疮",
    "术后切口",
    "耐药菌",
    "生物膜",
    "渗出液",
    "电导率",
    "湿润度",
    "清创",
    "换药",
    "成纤维细胞",
    "肉芽组织",
    "4320倍",
    "86.3%",
)

_VOCAB_INITIALIZED = False


def _ensure_vocab() -> None:
    global _VOCAB_INITIALIZED
    if not _VOCAB_INITIALIZED:
        for term in MEDICAL_DOMAIN_TERMS:
            jieba.add_word(term)
        _VOCAB_INITIALIZED = True


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_%.\-\u4e00-\u9fff]+")


def tokenize_medical_text(text: str) -> list[str]:
    """Tokenize Chinese/English clinical and nanozyme text into normalized lowercase tokens."""
    _ensure_vocab()
    raw_tokens = jieba.cut_for_search(text)
    tokens: list[str] = []
    for tok in raw_tokens:
        cleaned = tok.strip().lower()
        if not cleaned:
            continue
        if _TOKEN_RE.fullmatch(cleaned) and (len(cleaned) > 1 or cleaned.isalnum()):
            tokens.append(cleaned)
    return tokens


@dataclass(slots=True)
class IndexedChildChunk:
    """In-memory snapshot of an indexed CHILD chunk for fast BM25 retrieval."""

    chunk_id: int
    doc_id: int
    parent_chunk_id: int | None
    title: str
    source_type: str
    evidence_level: str
    year: int
    doi_or_ref: str
    wound_tags: list[str]
    section_title: str
    page_ref: str
    content: str
    supported_assertions: list[str]
    tokens: list[str]


class MedicalBM25Index:
    """Zero-network offline BM25 index over `t_knowledge_chunk(chunk_role='CHILD')`."""

    def __init__(self) -> None:
        self._items: list[IndexedChildChunk] = []
        self._bm25: BM25Okapi | None = None
        self._fingerprint: tuple[int, int] = (0, 0)

    def clear(self) -> None:
        self._items = []
        self._bm25 = None
        self._fingerprint = (0, 0)

    async def sync_from_db(self, session: AsyncSession, *, force: bool = False) -> int:
        """Synchronize the BM25 index from DB if chunk count/max_id changed or `force=True`."""
        rows = (
            await session.execute(
                select(KnowledgeChunk, KnowledgeDoc)
                .join(KnowledgeDoc, KnowledgeChunk.doc_id == KnowledgeDoc.id)
                .where(
                    KnowledgeChunk.chunk_role == "CHILD",
                    KnowledgeDoc.status == "INDEXED",
                )
                .order_by(KnowledgeChunk.id.asc())
            )
        ).all()

        count = len(rows)
        max_id = rows[-1][0].id if rows else 0
        fp = (count, max_id)
        if not force and fp == self._fingerprint and self._bm25 is not None:
            return count

        items: list[IndexedChildChunk] = []
        corpus: list[list[str]] = []
        for chunk, doc in rows:
            try:
                tags = json.loads(doc.wound_tags_json)
                if not isinstance(tags, list):
                    tags = []
            except (ValueError, TypeError):
                tags = []
            try:
                assertions = json.loads(chunk.supported_assertions_json)
                if not isinstance(assertions, list):
                    assertions = []
            except (ValueError, TypeError):
                assertions = []

            combined = f"{doc.title} {chunk.section_title} {chunk.content} {' '.join(tags)}"
            tokens = tokenize_medical_text(combined)
            items.append(
                IndexedChildChunk(
                    chunk_id=chunk.id,
                    doc_id=doc.id,
                    parent_chunk_id=chunk.parent_chunk_id,
                    title=doc.title,
                    source_type=doc.source_type,
                    evidence_level=doc.evidence_level,
                    year=doc.year,
                    doi_or_ref=doc.doi_or_ref,
                    wound_tags=[str(t) for t in tags],
                    section_title=chunk.section_title,
                    page_ref=chunk.page_ref,
                    content=chunk.content,
                    supported_assertions=[str(a) for a in assertions],
                    tokens=tokens,
                )
            )
            corpus.append(tokens or ["empty"])

        self._items = items
        self._bm25 = BM25Okapi(corpus) if corpus else None
        self._fingerprint = fp
        return count

    def search(
        self,
        query: str,
        *,
        wound_type: str | None = None,
        top_k: int = 10,
    ) -> list[tuple[IndexedChildChunk, float]]:
        """Score CHILD chunks using BM25 + optional wound-type tag relevance boost."""
        if not self._items or self._bm25 is None:
            return []

        q_tokens = tokenize_medical_text(query)
        if not q_tokens:
            return [(item, 0.1) for item in self._items[:top_k]]

        raw_scores = self._bm25.get_scores(q_tokens)
        wound_upper = wound_type.upper() if wound_type else None
        q_lower = query.lower()

        scored: list[tuple[IndexedChildChunk, float]] = []
        for item, base_score in zip(self._items, raw_scores, strict=True):
            score = float(base_score)
            # Small deterministic boost if wound_type matches document tags
            if wound_upper and any(wound_upper in t.upper() for t in item.wound_tags):
                score += 0.45
            # Exact substring match boost for key biomedical acronyms (e.g., ZFMs, LACS, MRSA)
            text_lower = f"{item.title} {item.section_title} {item.content}".lower()
            for term in ("zfms", "lacs", "mrsa", "iwgdf", "ssi", "pod", "sod", "4320"):
                if term in q_lower and term in text_lower:
                    score += 0.6
            if score > 0.0:
                scored.append((item, score))

        if not scored:
            # Fallback to top chunks with minimal positive score when query has unseen terms
            scored = [(item, 0.05) for item in self._items[:top_k]]

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]


_global_bm25_index = MedicalBM25Index()


def get_bm25_index() -> MedicalBM25Index:
    """Return the shared in-process BM25 index instance."""
    return _global_bm25_index
