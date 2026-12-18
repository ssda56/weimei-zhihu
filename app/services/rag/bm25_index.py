"""Offline Chinese medical BM25 index using `jieba` + `rank-bm25`."""

import hashlib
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
        self._items_by_id: dict[int, IndexedChildChunk] = {}
        self._bm25: BM25Okapi | None = None
        self._fingerprint: tuple[int, int, str] = (0, 0, "")

    def clear(self) -> None:
        self._items = []
        self._items_by_id = {}
        self._bm25 = None
        self._fingerprint = (0, 0, "")

    def get_item_by_chunk_id(self, chunk_id: int) -> IndexedChildChunk | None:
        """Return an indexed CHILD chunk snapshot by its database `chunk_id`."""
        return self._items_by_id.get(chunk_id)

    async def sync_from_db(self, session: AsyncSession, *, force: bool = False) -> int:
        """Synchronize the BM25 index from DB if chunks/assertions changed or `force=True`."""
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
        assertions_digest = hashlib.sha256(
            "\x00".join(chunk.supported_assertions_json for chunk, _ in rows).encode("utf-8")
        ).hexdigest()[:16]
        fp = (count, max_id, assertions_digest)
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

        q_tokens = tokenize_medical_text(query)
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
