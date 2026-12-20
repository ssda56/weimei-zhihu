"""Offline Chinese medical BM25 index using jieba and a local SQLite FTS5 index."""

import asyncio
import json
import re
import sqlite3
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

import jieba
from sqlalchemy import String, cast, event, func, inspect, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import KnowledgeChunk, KnowledgeDoc
from app.models.base import now_mysql_naive
from app.services.rag.workers import run_blocking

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
            if cleaned.endswith("倍") and cleaned[:-1].isdigit():
                tokens.append(cleaned[:-1])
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
    title_zh: str = ""
    collection_name: str = ""
    source_origin: str = "LOCAL_UPLOAD"
    pmid: str | None = None
    pmcid: str | None = None
    doi_normalized: str | None = None
    content_scope: str = "FULL_TEXT"
    journal: str = ""
    authors: list[str] = field(default_factory=list)
    publication_types: list[str] = field(default_factory=list)


@event.listens_for(Session, "before_flush")
def _touch_documents(session: Session, flush_context: Any, instances: Any) -> None:
    """Invalidate modified documents, including ORM changes on MySQL without triggers."""
    affected: set[int] = set()
    dirty = session.dirty
    outdated = {
        obj.doc_id for obj in dirty if isinstance(obj, KnowledgeChunk) and session.is_modified(obj)
    }
    if outdated and session.get_bind().dialect.name != "sqlite":
        session.execute(
            update(KnowledgeDoc).where(KnowledgeDoc.id.in_(outdated)).values(assertions_version=0)
        )
    for obj in session.new.union(dirty).union(session.deleted):
        if isinstance(obj, KnowledgeChunk) and obj.doc_id is not None:
            if obj in dirty and session.get_bind().dialect.name == "sqlite":
                # The update trigger also touches the previous owner on reassignment.
                continue
            affected.add(obj.doc_id)
        elif (
            isinstance(obj, KnowledgeDoc)
            and obj in dirty
            and any(
                a.history.has_changes()
                for a in inspect(obj).attrs
                if a.key
                not in {
                    "chunks",
                    "vector_status",
                    "vector_error",
                    "vector_indexed_at",
                    "vector_cleanup_pending",
                }
            )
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
        tokenize_medical_text(
            f"{doc.title} {doc.title_zh} {chunk.section_title} {chunk.content} {' '.join(tags)}"
        )
        if tokenize
        else []
    )
    return IndexedChildChunk(
        chunk_id=chunk.id,
        doc_id=doc.id,
        parent_chunk_id=chunk.parent_chunk_id,
        title=doc.title,
        title_zh=doc.title_zh,
        collection_name=doc.collection_name,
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
        source_origin=doc.source_origin,
        pmid=doc.pmid,
        pmcid=doc.pmcid,
        doi_normalized=doc.doi_normalized,
        content_scope=doc.content_scope,
        journal=doc.journal,
        authors=_strings(doc.authors_json or "[]"),
        publication_types=_strings(doc.publication_types_json or "[]"),
    )


async def _probe(session: AsyncSession) -> tuple[Any, ...]:
    """One result row. Both aggregates use only metadata and indexed CHILD keys."""
    c, d = KnowledgeChunk, KnowledgeDoc
    children = (
        select(
            func.count().label("n"),
            func.coalesce(func.max(c.id), 0).label("last_id"),
            func.max(c.updated_at).label("stamp"),
        )
        .where(c.chunk_role == "CHILD")
        .subquery()
    )
    docs = (
        select(
            func.count().label("n"),
            func.coalesce(func.max(d.id), 0).label("last_id"),
            func.coalesce(func.sum(d.id), 0).label("ids"),
            func.coalesce(func.sum(d.content_version), 0).label("versions"),
            func.coalesce(cast(func.max(d.updated_at), String), "").label("stamp"),
        )
        .where(d.status == "INDEXED", d.is_deleted.is_(False))
        .subquery()
    )
    stmt = select(docs, children).select_from(docs.join(children, true()))
    return tuple((await session.execute(stmt)).one())


_SCHEMA_VERSION = "3"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS indexed_docs(
 doc_id INTEGER PRIMARY KEY, content_version INTEGER, updated_at TEXT, chunk_count INTEGER,
 title TEXT,title_zh TEXT,collection_name TEXT, source_type TEXT, evidence_level TEXT, year INTEGER,
 doi_or_ref TEXT, wound_tags_json TEXT,source_origin TEXT,pmid TEXT,pmcid TEXT,
 doi_normalized TEXT,content_scope TEXT,
 journal TEXT,authors_json TEXT,publication_types_json TEXT);
CREATE TABLE IF NOT EXISTS indexed_chunks(
 chunk_id INTEGER PRIMARY KEY,doc_id INTEGER,parent_chunk_id INTEGER,section_title TEXT,
 page_ref TEXT,content TEXT,supported_assertions_json TEXT);
CREATE INDEX IF NOT EXISTS idx_indexed_chunks_doc ON indexed_chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
 chunk_id UNINDEXED,tokens,tokenize="unicode61 remove_diacritics 0 tokenchars '%._-'");
"""

_ITEM_SQL = """
SELECT c.chunk_id,c.doc_id,c.parent_chunk_id,d.title,d.title_zh,d.collection_name,
 d.source_type,d.evidence_level,
 d.year,d.doi_or_ref,d.wound_tags_json,c.section_title,c.page_ref,c.content,
 c.supported_assertions_json,f.tokens,d.source_origin,d.pmid,d.pmcid,
 d.doi_normalized,d.content_scope,d.journal,d.authors_json,d.publication_types_json
FROM indexed_chunks c JOIN indexed_docs d ON d.doc_id=c.doc_id
JOIN chunks_fts f ON f.rowid=c.chunk_id
"""


def _item(row: sqlite3.Row) -> IndexedChildChunk:
    return IndexedChildChunk(
        chunk_id=row["chunk_id"],
        doc_id=row["doc_id"],
        parent_chunk_id=row["parent_chunk_id"],
        title=row["title"],
        title_zh=row["title_zh"],
        collection_name=row["collection_name"],
        source_type=row["source_type"],
        evidence_level=row["evidence_level"],
        year=row["year"],
        doi_or_ref=row["doi_or_ref"],
        wound_tags=_strings(row["wound_tags_json"]),
        section_title=row["section_title"],
        page_ref=row["page_ref"],
        content=row["content"],
        supported_assertions=_strings(row["supported_assertions_json"]),
        tokens=row["tokens"].split(),
        source_origin=row["source_origin"],
        pmid=row["pmid"],
        pmcid=row["pmcid"],
        doi_normalized=row["doi_normalized"],
        content_scope=row["content_scope"],
        journal=row["journal"],
        authors=_strings(row["authors_json"]),
        publication_types=_strings(row["publication_types_json"]),
    )


class _ItemLookup(MutableMapping[int, IndexedChildChunk]):
    """Read through by id. Only explicit overrides and evictions occupy Python memory."""

    def __init__(self, index: "MedicalBM25Index") -> None:
        self.index = index
        self.overrides: OrderedDict[int, IndexedChildChunk | None] = OrderedDict()

    def __getitem__(self, key: int) -> IndexedChildChunk:
        if key in self.overrides:
            item = self.overrides[key]
            if item is None:
                raise KeyError(key)
            return item
        with self.index._read_lock:
            row = self.index._reader.execute(_ITEM_SQL + " WHERE c.chunk_id=?", (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return _item(row)

    def _remember(self, key: int, value: IndexedChildChunk | None) -> None:
        self.overrides[key] = value
        if len(self.overrides) > 256:
            self.overrides.popitem(last=False)

    def __setitem__(self, key: int, value: IndexedChildChunk) -> None:
        # Restoring an evicted snapshot should not pin another copy of its text.
        self.overrides.pop(key, None)
        if self.get(key) != value:
            self._remember(key, value)

    def __delitem__(self, key: int) -> None:
        if key not in self:
            raise KeyError(key)
        self._remember(key, None)

    def __iter__(self) -> Iterator[int]:
        with self.index._read_lock:
            for (key,) in self.index._reader.execute("SELECT chunk_id FROM indexed_chunks"):
                if key not in self.overrides:
                    yield key
        yield from (k for k, v in self.overrides.items() if v is not None)

    def __len__(self) -> int:
        return sum(1 for _ in self) if self.overrides else self.index._count()


def _open_index(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if (
            tables
            and "index_meta" not in tables
            and not tables.intersection({"indexed_docs", "chunks_fts"})
        ):
            raise ValueError("Refusing to replace a non-index SQLite database")
        conn.execute("PRAGMA journal_mode=WAL")
        if tables:
            meta = dict(conn.execute("SELECT key,value FROM index_meta"))
            if (
                meta.get("schema_version") != _SCHEMA_VERSION
                or not {"indexed_docs", "indexed_chunks", "chunks_fts"} <= tables
            ):
                raise sqlite3.DatabaseError("Incompatible FTS schema")
            if "fingerprint" in meta:
                try:
                    fp = json.loads(meta["fingerprint"])
                    if not isinstance(fp, list) or len(fp) != 8:
                        raise ValueError
                    for number in (0, 1, 2, 3, 5, 6):
                        int(fp[number])
                    if fp[7] != "None":
                        datetime.fromisoformat(fp[7])
                except (ValueError, TypeError) as exc:
                    raise sqlite3.DatabaseError("Invalid index fingerprint") from exc
            conn.execute(_ITEM_SQL + " LIMIT 0")
        else:
            with conn:
                conn.executescript("BEGIN IMMEDIATE;" + _SCHEMA)
                conn.execute(
                    "INSERT OR IGNORE INTO index_meta VALUES('schema_version',?)",
                    (_SCHEMA_VERSION,),
                )
        return conn
    except BaseException:
        conn.close()
        raise


def _connect(path: str) -> sqlite3.Connection:
    if path == ":memory:":
        return _open_index(path)
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _open_index(path)
    except sqlite3.DatabaseError as exc:
        # Never treat lock contention, permissions, or a full disk as corruption.
        if getattr(exc, "sqlite_errorcode", None) not in (
            None,
            sqlite3.SQLITE_CORRUPT,
            sqlite3.SQLITE_NOTADB,
            sqlite3.SQLITE_ERROR,
        ):
            raise
        backup = file.with_name(f"{file.name}.invalid-{uuid4().hex}")
        for suffix in ("", "-wal", "-shm"):
            old = Path(path + suffix)
            if old.exists():
                old.rename(str(backup) + suffix)
        return _open_index(path)


class MedicalBM25Index:
    """A derived FTS5 snapshot. WAL readers see the previous generation until commit."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        self.path = str(path)
        self._sync_lock = asyncio.Lock()
        self._write_lock = threading.RLock()
        self._writer = _connect(self.path)
        self._read_lock = threading.RLock()
        if self.path == ":memory:":
            self._reader = self._writer
            self._read_lock = self._write_lock
        else:
            self._reader = sqlite3.connect(self.path, check_same_thread=False)
            self._reader.row_factory = sqlite3.Row
        self._items_by_id = _ItemLookup(self)

    def close(self) -> None:
        with self._write_lock, self._read_lock:
            self._reader.close()
            if self._writer is not self._reader:
                self._writer.close()

    def clear(self) -> None:
        with self._write_lock, self._writer:
            for table in ("chunks_fts", "indexed_chunks", "indexed_docs"):
                self._writer.execute(f"DELETE FROM {table}")
            self._writer.execute("DELETE FROM index_meta WHERE key='fingerprint'")
            self._items_by_id.overrides.clear()

    @property
    def _fingerprint(self) -> tuple[Any, ...]:
        with self._read_lock:
            return self._read_fp(self._reader)

    @staticmethod
    def _read_fp(conn: sqlite3.Connection) -> tuple[Any, ...]:
        row = conn.execute("SELECT value FROM index_meta WHERE key='fingerprint'").fetchone()
        return tuple(json.loads(row[0])) if row else ()

    def _count(self) -> int:
        with self._read_lock:
            return int(
                self._reader.execute(
                    "SELECT COALESCE(SUM(chunk_count),0) FROM indexed_docs"
                ).fetchone()[0]
            )

    def get_item_by_chunk_id(self, chunk_id: int) -> IndexedChildChunk | None:
        return self._items_by_id.get(chunk_id)

    def _remove(self, ids: set[int]) -> None:
        with self._write_lock:
            args = [(i,) for i in ids]
            self._writer.executemany(
                """DELETE FROM chunks_fts WHERE rowid IN
                (SELECT chunk_id FROM indexed_chunks WHERE doc_id=?)""",
                args,
            )
            self._writer.executemany("DELETE FROM indexed_chunks WHERE doc_id=?", args)
            self._writer.executemany("DELETE FROM indexed_docs WHERE doc_id=?", args)

    def _write_batch(self, docs: list[KnowledgeDoc], chunks: list[KnowledgeChunk]) -> None:
        by_id = {d.id: d for d in docs}
        counts = Counter(c.doc_id for c in chunks)
        tokens = []
        for c in chunks:
            item = indexed_child(c, by_id[c.doc_id], tokenize=True)
            tokens.append((c.id, c.id, " ".join(item.tokens)))
        with self._write_lock:
            self._writer.executemany(
                "INSERT INTO indexed_docs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    (
                        d.id,
                        d.content_version,
                        str(d.updated_at),
                        counts[d.id],
                        d.title,
                        d.title_zh,
                        d.collection_name,
                        d.source_type,
                        d.evidence_level,
                        d.year,
                        d.doi_or_ref,
                        d.wound_tags_json,
                        d.source_origin,
                        d.pmid,
                        d.pmcid,
                        d.doi_normalized,
                        d.content_scope,
                        d.journal,
                        d.authors_json,
                        d.publication_types_json,
                    )
                    for d in docs
                ),
            )
            self._writer.executemany(
                "INSERT INTO indexed_chunks VALUES(?,?,?,?,?,?,?)",
                (
                    (
                        c.id,
                        c.doc_id,
                        c.parent_chunk_id,
                        c.section_title,
                        c.page_ref,
                        c.content,
                        c.supported_assertions_json,
                    )
                    for c in chunks
                ),
            )
            self._writer.executemany(
                "INSERT INTO chunks_fts(rowid,chunk_id,tokens) VALUES(?,?,?)", tokens
            )

    def _begin(self) -> tuple[tuple[Any, ...], dict[int, tuple[int, str]], dict[int, int]]:
        with self._write_lock:
            self._writer.execute("BEGIN IMMEDIATE")
            rows = self._writer.execute(
                "SELECT doc_id,content_version,updated_at,chunk_count FROM indexed_docs"
            ).fetchall()
            return (
                self._read_fp(self._writer),
                {r[0]: (r[1], r[2]) for r in rows},
                {r[0]: r[3] for r in rows},
            )

    def _finish(self, fp: tuple[Any, ...] | None) -> None:
        with self._write_lock:
            if fp is None:
                self._writer.rollback()
                return
            with self._writer:
                self._writer.execute(
                    "INSERT OR REPLACE INTO index_meta VALUES('fingerprint',?)", (json.dumps(fp),)
                )
            self._items_by_id.overrides.clear()

    def _matching_count(self, fp: tuple[Any, ...]) -> int | None:
        with self._read_lock:
            return self._count() if fp == self._fingerprint else None

    async def sync_from_db(
        self, session: AsyncSession, *, force: bool = False, release_reads: bool = False
    ) -> int:
        raw = await _probe(session)
        if release_reads:
            await session.commit()
        fp = tuple(str(x) for x in raw)
        if not force and (self._reader is not self._writer or not self._sync_lock.locked()):
            count = await run_blocking(self._matching_count, fp)
            if count is not None:
                return count
        async with self._sync_lock:
            try:
                previous, local, counts = await run_blocking(self._begin)
                if force or previous != fp:
                    await self._refresh(session, previous, local, counts, fp, force, release_reads)
                await run_blocking(self._finish, fp)
            except BaseException:
                await run_blocking(self._finish, None)
                raise
            return await run_blocking(self._count)

    async def _refresh(
        self,
        session: AsyncSession,
        previous: tuple[Any, ...],
        local: dict[int, tuple[int, str]],
        counts: dict[int, int],
        fp: tuple[Any, ...],
        force: bool,
        release_reads: bool,
    ) -> None:
        d, c = KnowledgeDoc, KnowledgeChunk
        rows = await session.execute(
            select(d.id, d.content_version, d.updated_at).where(
                d.status == "INDEXED", d.is_deleted.is_(False)
            )
        )
        current = {key: (version, str(stamp)) for key, version, stamp in rows}
        dirty = {key for key, value in current.items() if force or local.get(key) != value}
        deleted = local.keys() - current.keys()
        if previous and session.get_bind().dialect.name == "mysql" and previous[-1] != "None":
            newer = (
                select(c.doc_id)
                .where(c.chunk_role == "CHILD", c.updated_at > datetime.fromisoformat(previous[-1]))
                .distinct()
            )
            dirty.update(set(current).intersection(await session.scalars(newer)))
        # Raw deletes have no timestamp. Reconcile per-document counts from the
        # (doc_id, chunk_role) covering index when the global cardinality changes.
        if previous and (
            int(fp[5]) < int(previous[5])
            or (previous[5:7] != fp[5:7] and not (current.keys() - local.keys()))
        ):
            totals = dict(
                (
                    await session.execute(
                        select(c.doc_id, func.count())
                        .where(c.chunk_role == "CHILD")
                        .group_by(c.doc_id)
                    )
                ).all()
            )
            dirty.update(key for key in current if counts.get(key) != totals.get(key, 0))
        if release_reads:
            await session.commit()
        await run_blocking(self._remove, deleted | dirty)
        ids = sorted(dirty)
        for start in range(0, len(ids), 25):
            batch = ids[start : start + 25]
            docs = list(
                await session.scalars(
                    select(d)
                    .where(d.id.in_(batch), d.status == "INDEXED", d.is_deleted.is_(False))
                    .execution_options(populate_existing=True)
                )
            )
            chunks = list(
                await session.scalars(
                    select(c)
                    .where(c.doc_id.in_([doc.id for doc in docs]), c.chunk_role == "CHILD")
                    .execution_options(populate_existing=True)
                )
            )
            if release_reads:
                await session.commit()
            await run_blocking(self._write_batch, docs, chunks)

    def search(
        self, query: str, *, wound_type: str | None = None, top_k: int = 10
    ) -> list[tuple[IndexedChildChunk, float]]:
        unique_q_tokens = list(dict.fromkeys(_query_tokens(query)))
        if not unique_q_tokens or top_k <= 0:
            return []
        match = " OR ".join('"' + token.replace('"', '""') + '"' for token in unique_q_tokens)
        # FTS5 rank defaults to bm25(chunks_fts). Materialize only rowids and
        # ranks first so that the full text is fetched for at most M candidates.
        with self._read_lock:
            rows = self._reader.execute(
                """
                WITH hits AS MATERIALIZED (
                  SELECT rowid,rank FROM chunks_fts WHERE chunks_fts MATCH ?
                  ORDER BY rank LIMIT ?
                )
                """
                + _ITEM_SQL.replace("d.publication_types_json", "d.publication_types_json,h.rank")
                + " JOIN hits h ON h.rowid=c.chunk_id ORDER BY h.rank",
                (match, max(top_k * 8, 80)),
            ).fetchall()
        wound_upper = wound_type.upper() if wound_type else None
        q_lower = query.lower()
        active_acronyms = [(term, pat) for term, pat in _KEY_BIOMED_ACRONYMS if pat.search(q_lower)]
        scored: list[tuple[IndexedChildChunk, float]] = []
        for row in rows:
            item = _item(row)
            bm25_raw = max(0.0, -float(row["rank"]))
            item_token_set = set(item.tokens)
            matched_tokens = [tok for tok in unique_q_tokens if tok in item_token_set]

            text_lower = f"{item.title} {item.title_zh} {item.section_title} {item.content}".lower()
            acronym_boost = 0.0
            for _term, pat in active_acronyms:
                if pat.search(text_lower):
                    acronym_boost += 0.6

            # FTS5 floors common-term IDF at 1e-6. Recover overlap
            # strictly when genuine vocabulary tokens overlap.
            small_corpus_overlap = 0.0
            if bm25_raw < 0.001 and matched_tokens:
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


_global_bm25_index: MedicalBM25Index | None = None


def get_bm25_index(settings: Settings | None = None) -> MedicalBM25Index:
    """Use the configured lifespan index, or a private memory database for tests."""
    global _global_bm25_index
    path = (
        str(settings.rag_bm25_index_path) if settings and settings.app_env != "test" else ":memory:"
    )
    if _global_bm25_index is None or (settings and path != _global_bm25_index.path):
        close_bm25_index()
        _global_bm25_index = MedicalBM25Index(path)
    return _global_bm25_index


def close_bm25_index() -> None:
    global _global_bm25_index
    if _global_bm25_index is not None:
        _global_bm25_index.close()
        _global_bm25_index = None
