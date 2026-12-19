"""Offline Chinese medical BM25 index using `jieba` + `rank-bm25`."""

import json
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jieba
from rank_bm25 import BM25Okapi
from sqlalchemy import ColumnElement, LargeBinary, String, cast, event, func, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models import KnowledgeChunk, KnowledgeDoc
from app.models.base import now_mysql_naive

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
_HAS_ALNUM_OR_CJK_RE = re.compile(r"[a-zA-Z0-9\u4e00-\u9fff]")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "的",
        "了",
        "和",
        "与",
        "及",
        "或",
        "在",
        "是",
        "有",
        "为",
        "对",
        "中",
        "以",
        "可",
        "将",
        "由",
        "其",
        "该",
        "被",
        "从",
        "到",
        "等",
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "are",
        "was",
        "were",
        "has",
        "have",
        "can",
        "may",
    }
)
_KEY_BIOMED_ACRONYMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("zfms", re.compile(r"(?<![a-z])zfms(?![a-z])")),
    ("lacs", re.compile(r"(?<![a-z])lacs(?![a-z])")),
    ("mrsa", re.compile(r"(?<![a-z])mrsa(?![a-z])")),
    ("iwgdf", re.compile(r"(?<![a-z])iwgdf(?![a-z])")),
    ("ssi", re.compile(r"(?<![a-z])ssi(?![a-z])")),
    ("pod", re.compile(r"(?<![a-z])pod(?![a-z])")),
    ("sod", re.compile(r"(?<![a-z])sod(?![a-z])")),
    ("ros", re.compile(r"(?<![a-z])ros(?![a-z])")),
    ("ph", re.compile(r"(?<![a-z])ph(?![a-z])")),
    ("4320", re.compile(r"(?<!\d)4320(?!\d)")),
)

MIN_BM25_LEXICAL_SCORE = 0.25


def tokenize_medical_text(text: str) -> list[str]:
    """Tokenize Chinese/English clinical and nanozyme text into normalized lowercase tokens."""
    _ensure_vocab()
    raw_tokens = jieba.cut_for_search(text)
    tokens: list[str] = []
    for tok in raw_tokens:
        cleaned = tok.strip().strip(".-_").lower()
        if not cleaned or cleaned in _STOPWORDS:
            continue
        if not _HAS_ALNUM_OR_CJK_RE.search(cleaned):
            continue
        if _TOKEN_RE.fullmatch(cleaned) and (len(cleaned) > 1 or cleaned.isalnum()):
            tokens.append(cleaned)
    return tokens


@lru_cache(maxsize=128)
def _query_tokens(query: str) -> tuple[str, ...]:
    return tuple(tokenize_medical_text(query))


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


@event.listens_for(Session, "before_flush")
def _touch_documents(session: Session, flush_context: Any, instances: Any) -> None:
    """Increment once per affected document per flush, atomically across workers."""
    affected: set[int] = set()
    for obj in session.new.union(session.dirty).union(session.deleted):
        if isinstance(obj, KnowledgeChunk) and obj.doc_id is not None:
            affected.add(obj.doc_id)
        elif (
            isinstance(obj, KnowledgeDoc)
            and obj in session.dirty
            and session.is_modified(obj, include_collections=False)
        ):
            affected.add(obj.id)
    if affected:
        session.execute(
            update(KnowledgeDoc)
            .where(KnowledgeDoc.id.in_(affected))
            .values(content_version=KnowledgeDoc.content_version + 1, updated_at=now_mysql_naive())
        )


def _strings(raw: str) -> list[str]:
    try:
        values = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return [str(v) for v in values] if isinstance(values, list) else []


def indexed_child(
    chunk: KnowledgeChunk, doc: KnowledgeDoc, *, tokenize: bool = False
) -> IndexedChildChunk:
    tags = _strings(doc.wound_tags_json)
    tokens = (
        tokenize_medical_text(f"{doc.title} {chunk.section_title} {chunk.content} {' '.join(tags)}")
        if tokenize
        else []
    )
    return IndexedChildChunk(
        chunk_id=chunk.id,
        doc_id=doc.id,
        parent_chunk_id=chunk.parent_chunk_id,
        title=doc.title,
        source_type=doc.source_type,
        evidence_level=doc.evidence_level,
        year=doc.year,
        doi_or_ref=doc.doi_or_ref,
        wound_tags=tags,
        section_title=chunk.section_title,
        page_ref=chunk.page_ref,
        content=chunk.content,
        supported_assertions=_strings(chunk.supported_assertions_json),
        tokens=tokens,
    )


def _sqlite_crc(conn: Connection) -> None:
    if not conn.info.get("rag_crc32"):
        conn.connection.create_function("rag_crc32", 1, zlib.crc32, deterministic=True)
        conn.info["rag_crc32"] = True


async def _probe(session: AsyncSession) -> tuple[Any, ...]:
    """Only one aggregate row crosses the result boundary, even for out-of-band edits."""
    c, d = KnowledgeChunk, KnowledgeDoc
    fields = (d.title, d.wound_tags_json, c.section_title, c.content, c.supported_assertions_json)
    columns: list[ColumnElement[Any]] = [
        func.count(c.id),
        func.coalesce(func.max(c.id), 0),
        func.coalesce(func.sum(c.id), 0),
        func.count(d.id.distinct()),
        func.coalesce(func.sum(d.content_version), 0),
        func.coalesce(cast(func.max(d.updated_at), String), ""),
        func.coalesce(func.sum(sum(func.length(f) for f in fields)), 0),
    ]
    if session.get_bind().dialect.name == "mysql":
        columns.append(func.bit_xor(func.crc32(func.concat_ws("|", c.id, *fields))))
    else:
        await (await session.connection()).run_sync(_sqlite_crc)
        joined: ColumnElement[str] = cast(c.id, String)
        for field in fields:
            joined = joined + "|" + field
        columns.append(func.sum(func.rag_crc32(cast(joined, LargeBinary))))
    stmt = (
        select(*columns)
        .select_from(c)
        .join(d, c.doc_id == d.id)
        .where(c.chunk_role == "CHILD", d.status == "INDEXED")
    )
    return tuple((await session.execute(stmt)).one())


class MedicalBM25Index:
    """Zero-network offline BM25 index over `t_knowledge_chunk(chunk_role='CHILD')`."""

    def __init__(self) -> None:
        self._items: list[IndexedChildChunk] = []
        self._items_by_id: dict[int, IndexedChildChunk] = {}
        self._bm25: BM25Okapi | None = None
        self._fingerprint: tuple[Any, ...] = ()

    def clear(self) -> None:
        self._items = []
        self._items_by_id = {}
        self._bm25 = None
        self._fingerprint = ()

    def get_item_by_chunk_id(self, chunk_id: int) -> IndexedChildChunk | None:
        """Return an indexed CHILD chunk snapshot by its database `chunk_id`."""
        return self._items_by_id.get(chunk_id)

    async def sync_from_db(self, session: AsyncSession, *, force: bool = False) -> int:
        """Synchronize the BM25 index from DB if chunks/assertions changed or `force=True`."""
        fp = await _probe(session)
        count = int(fp[0])
        if not force and fp == self._fingerprint and (self._bm25 is not None or count == 0):
            return count
        rows = await session.execute(
            select(KnowledgeChunk, KnowledgeDoc)
            .join(KnowledgeDoc, KnowledgeChunk.doc_id == KnowledgeDoc.id)
            .where(KnowledgeChunk.chunk_role == "CHILD", KnowledgeDoc.status == "INDEXED")
            .order_by(KnowledgeChunk.id)
            .execution_options(populate_existing=True)
        )
        items = [indexed_child(chunk, doc, tokenize=True) for chunk, doc in rows]
        corpus = [item.tokens or ["empty"] for item in items]
        self._items = items
        self._items_by_id = {item.chunk_id: item for item in items}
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
        """Score CHILD chunks using BM25 + gated medical acronym & wound-type boosts."""
        if not self._items or self._bm25 is None:
            return []

        q_tokens = _query_tokens(query)
        if not q_tokens:
            return []

        unique_q_tokens = list(dict.fromkeys(q_tokens))
        raw_scores = self._bm25.get_scores(q_tokens)
        wound_upper = wound_type.upper() if wound_type else None
        q_lower = query.lower()
        active_acronyms = [(term, pat) for term, pat in _KEY_BIOMED_ACRONYMS if pat.search(q_lower)]

        scored: list[tuple[IndexedChildChunk, float]] = []
        for item, base_score in zip(self._items, raw_scores, strict=True):
            bm25_raw = max(0.0, float(base_score))
            item_token_set = set(item.tokens)
            matched_tokens = [tok for tok in unique_q_tokens if tok in item_token_set]

            text_lower = f"{item.title} {item.section_title} {item.content}".lower()
            acronym_boost = 0.0
            for _term, pat in active_acronyms:
                if pat.search(text_lower):
                    acronym_boost += 0.6

            # Small-corpus BM25Okapi IDF can clamp to 0 when df >= N/2; recover real token hits
            # strictly when genuine vocabulary tokens overlap.
            small_corpus_overlap = 0.0
            if bm25_raw == 0.0 and matched_tokens:
                meaningful_hits = [tok for tok in matched_tokens if len(tok) >= 2]
                if meaningful_hits:
                    small_corpus_overlap = round(
                        0.45 * len(meaningful_hits) * (len(meaningful_hits) / len(unique_q_tokens)),
                        4,
                    )

            lexical_score = bm25_raw + acronym_boost + small_corpus_overlap
            if lexical_score < MIN_BM25_LEXICAL_SCORE:
                continue

            # Apply wound_type tag boost ONLY after genuine lexical/acronym relevance is established
            score = lexical_score
            if wound_upper and any(wound_upper in t.upper() for t in item.wound_tags):
                score += 0.45
            scored.append((item, score))

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]


_global_bm25_index = MedicalBM25Index()


def get_bm25_index() -> MedicalBM25Index:
    """Return the shared in-process BM25 index instance."""
    return _global_bm25_index
