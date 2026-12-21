"""Durable doctor-owned local import sessions. Paths use server-generated identifiers only."""

import asyncio
import hashlib
import re
import shutil
from datetime import timedelta
from difflib import SequenceMatcher
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from uuid import uuid4

import httpx
import structlog
from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole
from app.models import KnowledgeDoc as Doc
from app.models import RagImportItem as Item
from app.models import RagImportSession as Batch
from app.models.base import now_mysql_naive
from app.services.rag.bm25_index import get_bm25_index
from app.services.rag.fulltext_fetcher import acquire
from app.services.rag.ingestion import (
    DocumentMetadata,
    ingest_document,
    normalize_doi,
    reindex_document_vectors,
)
from app.services.rag.medcite_parser import (
    Row,
    attachment_conflict_kind,
    canonical,
    digest,
    match,
    pdf_text,
    probe_pdf,
    unpack,
)
from app.services.rag.pubmed_classifier import classify
from app.services.rag.pubmed_client import PubMedClient
from app.services.rag.schemas import ImportMode, PubMedArticle, PubMedVerifyItem
from app.services.rag.workers import run_blocking


class UploadSpec(BaseModel):
    filename: str = Field(min_length=1, max_length=512)
    size_bytes: int = Field(gt=0)
    sha256: str | None = Field(None, pattern="^[a-fA-F0-9]{64}$")


class StartBatch(BaseModel):
    source_kind: Literal["MULTI_PDF", "ZIP_PDF", "MEDCITE_ZIP", "EXCEL_LIST"]
    files: list[UploadSpec] = Field(min_length=1)
    chunk_size: int | None = Field(None, gt=0)
    idempotency_key: str | None = Field(None, min_length=1, max_length=128)


class Selection(BaseModel):
    item_id: int
    selected: bool
    allow_upgrade: bool = False
    confirm_attachment: bool = False
    source_type: Literal["GUIDELINE", "SCI_PAPER", "PROJECT_EXP", "SOP"] | None = None
    evidence_level: Literal["LEVEL_1A", "LEVEL_2", "PRECLINICAL"] | None = None
    wound_tags: list[str] | None = Field(None, max_length=32)
    title: str | None = Field(None, min_length=1, max_length=512)
    authors: list[str] | str | None = None
    year: int | None = Field(None, ge=0, le=2100)


class SubmitBatch(BaseModel):
    import_mode: ImportMode = "PREFER_FULLTEXT"
    enrich_missing_fulltext: bool = False
    preserve_collection: bool = True
    items: list[Selection] = Field(min_length=1)


class ItemPatch(BaseModel):
    title: str | None = Field(None, max_length=512)
    authors: list[str] | str | None = None
    year: int | None = Field(None, ge=0, le=2100)
    doi_normalized: str | None = Field(None, max_length=256)
    pmid: str | None = Field(None, max_length=16)
    use_attachment_identity: bool = False
    detach_attachment: bool = False
    attachment_key: str | None = Field(None, min_length=1, max_length=64)


PREVIEWS = (
    "READY_FULLTEXT",
    "MISSING_ATTACHMENT",
    "DUPLICATE_IN_LIBRARY",
    "DUPLICATE_IN_BATCH",
    "UPGRADABLE_ABSTRACT",
    "UPGRADABLE_METADATA",
    "NEEDS_CONFIRM",
    "PARSE_FAILED",
)
ACTIVE = {"QUEUED", "RUNNING"}
REJECT = {"DUPLICATE_IN_LIBRARY", "DUPLICATE_IN_BATCH", "PARSE_FAILED"}


def check(ok: bool, message: str, code: int = 422) -> None:
    if not ok:
        raise HTTPException(code, message)


def assemble(
    folder: Path, files: list[Row], s: Settings
) -> tuple[str, list[Row], list[tuple[str, Path]]]:
    paths = []
    for f in files:
        idx = f["file_index"]
        path = folder / f"file{idx}"
        with path.open("wb") as out:
            for i in range(f["total_chunks"]):
                with (folder / f"{idx}-{i}").open("rb") as part:
                    shutil.copyfileobj(part, out, 65536)
        if path.stat().st_size != f["size_bytes"] or (
            f["sha256"] and digest(path) != f["sha256"].lower()
        ):
            raise ValueError("文件校验失败")
        paths.append((f["filename"], path))
    return unpack(paths, folder, s)


_CONFLICT_PREVIEW_STATUS = {
    "NONE": "READY_FULLTEXT",
    "WEAK_MATCH": "NEEDS_CONFIRM",
    "MISSING_IDENTITY": "NEEDS_CONFIRM",
    "IDENTITY_CONFLICT": "NEEDS_CONFIRM",
    "CORRUPT_ATTACHMENT": "PARSE_FAILED",
}


def base_preview_status(row: Row) -> str:
    """Reconstruct the attachment-only preview state before library/batch dedupe."""
    if not (row.get("attachment_key") or row.get("local_file")):
        return "MISSING_ATTACHMENT"
    return _CONFLICT_PREVIEW_STATUS.get(str(row.get("conflict_kind") or "NONE"), "NEEDS_CONFIRM")


def preview(rows: list[Row], docs: list[Any]) -> None:
    known: dict[str, Any] = {}
    titles: dict[str, int] = {}
    for d in docs:
        for k in (d.file_sha256, d.pmid, d.doi_normalized, getattr(d, "pmcid", None)):
            if k:
                known[str(k)] = d
        titles[canonical(d.title)] = d.id
    seen: set[str] = set()
    for row in rows:
        status = base_preview_status(row)
        row.pop("doc_id", None)
        row["identity_conflict"] = row.get("conflict_kind") == "IDENTITY_CONFLICT"
        keys = {str(row[k]) for k in ("sha256", "pmid", "doi_normalized", "pmcid") if row.get(k)}
        hits = {known[k].id: known[k] for k in keys if k in known}
        title = canonical(row.get("title") or "")
        if status not in {"NEEDS_CONFIRM", "PARSE_FAILED"}:
            if keys & seen:
                status = "DUPLICATE_IN_BATCH"
            elif len(hits) > 1:
                status = "NEEDS_CONFIRM"
                row["conflict_kind"] = "IDENTITY_CONFLICT"
                row["identity_conflict"] = True
                row["error"] = "多个标识指向不同文献"
            elif hits:
                doc = next(iter(hits.values()))
                row["doc_id"] = doc.id
                if (
                    not doc.is_deleted
                    and doc.content_scope in {"METADATA_ONLY", "ABSTRACT_ONLY"}
                    and (row.get("local_file") or row.get("pmid") or row.get("doi_normalized"))
                ):
                    status = (
                        "UPGRADABLE_METADATA"
                        if doc.content_scope == "METADATA_ONLY"
                        else "UPGRADABLE_ABSTRACT"
                    )
                else:
                    status = "DUPLICATE_IN_LIBRARY"
            elif title and (
                title in titles
                or any(
                    abs(len(t) - len(title)) < 5
                    and t[:8] == title[:8]
                    and SequenceMatcher(None, t, title).ratio() > 0.94
                    for t in titles
                )
            ):
                status = "NEEDS_CONFIRM"
                row["conflict_kind"] = "WEAK_MATCH"
                row["error"] = "存在相似标题，请核对"
            elif not title:
                status = "NEEDS_CONFIRM"
                row["conflict_kind"] = "MISSING_IDENTITY"
            seen.update(keys)
        article = PubMedArticle.model_construct(
            title=row.get("title") or "", journal=row.get("journal", "")
        )
        info = classify(article)
        row.update(
            preview_status=status,
            selected=status in {"READY_FULLTEXT", "MISSING_ATTACHMENT"},
            source_type=info.suggested_source_type,
            evidence_level=info.suggested_evidence_level,
            wound_tags=info.suggested_wound_tags,
            **info.model_dump(),
        )


def public_attachments(states: list[Row], rows: list[Row]) -> list[Row]:
    """Expose only a logical key and bibliographic identity, never a server path."""
    assigned = {row.get("attachment_key"): i for i, row in enumerate(rows, 1)}
    return [
        {
            "key": state["attachment_key"],
            "filename": state.get("filename", ""),
            "doi": state.get("doi_normalized"),
            "title": state.get("title") or "",
            "assigned_item_id": assigned.get(state["attachment_key"]),
        }
        for state in states
    ]


_CONFLICT_ERRORS = {
    "IDENTITY_CONFLICT": "附件 DOI/标题与条目身份冲突，请人工核对",
    "WEAK_MATCH": "附件仅标题或文件名匹配，请核对附件身份",
    "MISSING_IDENTITY": "附件缺少可用于核验的 DOI 或标题",
}


def refresh_identity(row: Row, states: dict[str, Row]) -> None:
    """Recompute attachment identity verdict from the current row fields."""
    key = row.get("attachment_key")
    state = states.get(str(key)) if key else None
    if state is None:
        row["conflict_kind"] = "NONE"
        row["attachment_doi"] = None
        row["attachment_title"] = None
        row["identity_conflict"] = False
        return
    row["attachment_doi"] = state.get("doi_normalized")
    row["attachment_title"] = state.get("title") or None
    kind = attachment_conflict_kind(row, state)
    row["conflict_kind"] = kind
    row["identity_conflict"] = kind == "IDENTITY_CONFLICT"
    if kind == "CORRUPT_ATTACHMENT":
        row["error"] = state.get("error") or "PDF 损坏、加密、超限或无可读正文"
    elif kind != "NONE":
        row["error"] = _CONFLICT_ERRORS[kind]


class BatchImportManager:
    def __init__(self, db: DatabaseManager, settings: Settings):
        self.db = db
        self.s = settings
        self.lock = asyncio.Lock()
        self.parse_slots = asyncio.Semaphore(min(2, settings.rag_batch_parse_concurrency))
        self.worker = asyncio.Semaphore(1)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.transport: httpx.AsyncBaseTransport | None = None
        self.stopping = False

    def folder(self, uid: str) -> Path:
        return self.s.rag_batch_tmp_dir / uid

    async def clean(self, uid: str) -> None:
        root = self.s.rag_batch_tmp_dir.resolve()
        folder = self.folder(uid)
        if folder.is_dir() and folder.resolve().parent == root and folder.resolve().name == uid:
            await run_blocking(shutil.rmtree, folder)

    async def get(self, uid: str, owner: int) -> Batch:
        async with self.db.sessionmaker() as db:
            b = await db.get(Batch, uid)
            if not b or b.owner != owner or b.uid != uid:
                raise HTTPException(404, "未找到导入任务")
            return b

    async def items(self, uid: str) -> list[Item]:
        async with self.db.sessionmaker() as db:
            return list(
                await db.scalars(select(Item).where(Item.session_uid == uid).order_by(Item.item_id))
            )

    async def save(self, b: Batch, *items: Item) -> None:
        async with self.db.sessionmaker() as db:
            for obj in (b, *items):
                flag_modified(obj, "data")
                db.add(obj)
            await db.commit()

    def view(self, b: Batch, items: list[Item] | None = None) -> Row:
        data = {k: v for k, v in b.data.items() if not k.startswith("_")}
        return dict(
            **data,
            session_uid=b.uid,
            status=b.status,
            stage=b.status,
            expires_at=b.expires_at,
            items=[
                dict(
                    **{
                        k: v
                        for k, v in i.data.items()
                        if not k.startswith("_") and k not in {"local_file", "recovering"}
                    },
                    item_id=i.item_id,
                    status=i.status,
                )
                for i in items or []
            ],
        )

    async def recent(self, owner: int, page: int, page_size: int) -> Row:
        async with self.db.sessionmaker() as db:
            q = select(Batch).where(Batch.owner == owner)
            total = await db.scalar(select(func.count()).select_from(q.subquery()))
            batches = await db.scalars(
                q.order_by(Batch.expires_at.desc()).offset((page - 1) * page_size).limit(page_size)
            )
            return dict(
                total=total, items=[self.view(b) for b in batches], page=page, page_size=page_size
            )

    async def start(self, user: TokenPayload, req: StartBatch) -> Row:
        s = self.s
        size = req.chunk_size or s.rag_batch_chunk_size_bytes
        check(
            size <= s.rag_batch_chunk_size_bytes
            and len(req.files) <= s.rag_batch_max_files
            and sum(f.size_bytes for f in req.files) <= s.rag_batch_max_upload_bytes,
            "上传超过限额",
            413,
        )
        files = []
        for i, f in enumerate(req.files):
            path = PureWindowsPath(f.filename)
            check(
                path.name == f.filename
                and ":" not in f.filename
                and path.suffix.lower() in {".zip", ".xlsx", ".pdf"},
                "文件名或类型不合法",
            )
            if path.suffix.lower() == ".zip":
                check(len(req.files) == 1, "压缩包须单独上传")
            else:
                check(f.size_bytes <= s.rag_batch_max_single_file_bytes, "单文件过大", 413)
            files.append(
                dict(
                    **f.model_dump(),
                    file_index=i,
                    total_chunks=(f.size_bytes + size - 1) // size,
                    received_chunks=[],
                )
            )
        check(sum(f["total_chunks"] for f in files) <= 10000, "分片数量过多")
        async with self.lock:
            if req.idempotency_key:
                async with self.db.sessionmaker() as db:
                    old = await db.scalar(
                        select(Batch).where(
                            Batch.owner == user.user_id, Batch.request_key == req.idempotency_key
                        )
                    )
                    if old:
                        check(old.data["_request"] == req.model_dump(), "幂等键已用于其他文件", 409)
                        return self.view(old)
            data = dict(
                source_kind=req.source_kind,
                files=files,
                chunk_size=size,
                summary={},
                completed_items=0,
                imported_count=0,
                upgraded_count=0,
                skipped_count=0,
                failed_count=0,
                _request=req.model_dump(),
                _name=user.full_name,
            )
            b = Batch(
                uid=uuid4().hex,
                owner=user.user_id,
                request_key=req.idempotency_key,
                status="UPLOADING",
                expires_at=now_mysql_naive() + timedelta(hours=s.rag_batch_session_ttl_hours),
                data=data,
            )
            self.folder(b.uid).mkdir(parents=True)
            await self.save(b)
            return self.view(b)

    async def chunk(
        self,
        owner: int,
        uid: str,
        index: int,
        file_index: int,
        part: UploadFile,
        checksum: str | None,
    ) -> Row:
        async with self.lock:
            b = await self.get(uid, owner)
            check(b.status == "UPLOADING" and b.expires_at > now_mysql_naive(), "上传已关闭", 409)
            files = b.data["files"]
            check(0 <= file_index < len(files), "文件编号错误")
            f = files[file_index]
            check(0 <= index < f["total_chunks"], "分片编号错误")
            size = b.data["chunk_size"]
            expected = min(size, f["size_bytes"] - index * size)
            target = self.folder(uid) / f"{file_index}-{index}"
            tmp = target.with_suffix(".part")

            def store() -> None:
                h = hashlib.sha256()
                try:
                    with tmp.open("wb") as out:
                        while block := part.file.read(65536):
                            check(out.tell() + len(block) <= expected, "分片过大", 413)
                            h.update(block)
                            out.write(block)
                        check(
                            out.tell() == expected
                            and (not checksum or checksum.lower() == h.hexdigest()),
                            "分片校验失败",
                        )
                    tmp.replace(target)
                finally:
                    tmp.unlink(missing_ok=True)

            await run_blocking(store)
            f["received_chunks"] = sorted(set(f["received_chunks"]) | {index})
            await self.save(b)
            return self.view(b)

    async def finalize(self, owner: int, uid: str) -> Row:
        async with self.lock:
            b = await self.get(uid, owner)
            if b.status == "PREVIEW":
                return self.view(b, await self.items(uid))
            check(
                b.status == "UPLOADING" and b.expires_at > now_mysql_naive(),
                "任务状态不允许解析",
                409,
            )
            check(
                all(len(f["received_chunks"]) == f["total_chunks"] for f in b.data["files"]),
                "分片不完整",
            )
            b.status = "PARSING"
            await self.save(b)
        try:
            kind, rows, pdfs = await run_blocking(
                assemble, self.folder(uid), b.data["files"], self.s
            )

            async def probe(name: str, path: Path) -> Row:
                async with self.parse_slots:
                    return await run_blocking(probe_pdf, path, name, self.s)

            parsed = await asyncio.gather(*(probe(*p) for p in pdfs))
            attachment_states = list(parsed)
            rows = await run_blocking(match, rows, attachment_states)
            check(len(rows) <= self.s.rag_batch_max_files, "文献数量超限")
            async with self.db.sessionmaker() as db:
                docs = (
                    await db.execute(
                        select(
                            Doc.id,
                            Doc.title,
                            Doc.file_sha256,
                            Doc.pmid,
                            Doc.doi_normalized,
                            Doc.content_scope,
                            Doc.is_deleted,
                            Doc.pmcid,
                        )
                    )
                ).all()
            await run_blocking(preview, rows, list(docs))
            attachments = public_attachments(attachment_states, rows)
            for row in rows:
                row["available_attachments"] = attachments
            items = [
                Item(session_uid=uid, item_id=i, status="PREVIEW", data=r)
                for i, r in enumerate(rows, 1)
            ]
            summary = {
                status.lower(): sum(r["preview_status"] == status for r in rows)
                for status in PREVIEWS
            }
            b.data.update(
                summary=dict(total=len(rows), **summary),
                source_kind=kind,
                attachments=attachments,
                _attachments=attachment_states,
            )
            b.status = "PREVIEW"
            await self.save(b, *items)
            return self.view(b, items)
        except BaseException as exc:
            b.status = "UPLOADING"
            await self.save(b)
            if isinstance(exc, Exception):
                raise HTTPException(422, "文献包校验失败，请检查格式、大小及文件完整性") from exc
            raise

    async def patch_item(self, owner: int, uid: str, item_id: int, patch: ItemPatch) -> Row:
        async with self.lock:
            b = await self.get(uid, owner)
            check(b.status == "PREVIEW", "仅预览状态可修改条目", 409)
            items = await self.items(uid)
            item = next((i for i in items if i.item_id == item_id), None)
            if item is None:
                raise HTTPException(404, "未找到条目")
            d = item.data
            fields = patch.model_dump(exclude_unset=True)
            if "title" in fields:
                d["title"] = (fields["title"] or "").strip()
            if "authors" in fields:
                raw_authors = fields["authors"] or []
                if isinstance(raw_authors, str):
                    d["authors"] = [
                        author.strip()
                        for author in re.split(r"[;；]", raw_authors)
                        if author.strip()
                    ]
                else:
                    d["authors"] = [
                        str(author).strip() for author in raw_authors if str(author).strip()
                    ]
            if "year" in fields:
                d["year"] = int(fields["year"] or 0)
            if "doi_normalized" in fields:
                raw_doi = (fields["doi_normalized"] or "").strip()
                if raw_doi:
                    normalized_doi = normalize_doi(raw_doi)
                    check(normalized_doi is not None, "DOI 格式无效")
                    d["doi_normalized"] = normalized_doi
                else:
                    d["doi_normalized"] = None
            if "pmid" in fields:
                raw_pmid = (fields["pmid"] or "").strip()
                if raw_pmid:
                    pmid_match = re.fullmatch(
                        r"(?:https?://pubmed\.ncbi\.nlm\.nih\.gov/)?([1-9]\d{0,8})/?",
                        raw_pmid,
                        re.I,
                    )
                    if pmid_match is None:
                        raise HTTPException(422, "PMID 格式无效")
                    d["pmid"] = pmid_match.group(1)
                else:
                    d["pmid"] = None
            check(
                not (
                    patch.detach_attachment
                    and (patch.attachment_key is not None or patch.use_attachment_identity)
                ),
                "解除附件时不能同时绑定或采用附件身份",
            )
            state_list = list(b.data.get("_attachments", []))
            states = {str(state["attachment_key"]): state for state in state_list}
            if patch.attachment_key is not None:
                check(patch.attachment_key in states, "附件编号无效")
            if patch.detach_attachment:
                for key in (
                    "attachment_key",
                    "attachment_doi",
                    "attachment_title",
                    "filename",
                    "local_file",
                    "sha256",
                    "pages",
                ):
                    d.pop(key, None)
            elif patch.attachment_key is not None:
                state = states[patch.attachment_key]
                d["attachment_key"] = patch.attachment_key
                d["attachment_doi"] = state.get("doi_normalized")
                d["attachment_title"] = state.get("title") or None
                for key in ("filename", "local_file", "sha256", "pages", "error"):
                    if state.get(key) is not None:
                        d[key] = state[key]
                    else:
                        d.pop(key, None)
                if not d.get("title"):
                    d["title"] = state.get("title") or ""
                if not d.get("doi_normalized"):
                    d["doi_normalized"] = state.get("doi_normalized")
                if not d.get("authors"):
                    d["authors"] = state.get("authors") or []
                if not d.get("year"):
                    d["year"] = state.get("year") or 0
            if patch.attachment_key is not None:
                # An attachment key is a logical single-owner binding. Moving it to this
                # item detaches the previous holder so batch dedupe never sees a duplicate.
                for other in items:
                    if (
                        other.item_id != item_id
                        and other.data.get("attachment_key") == patch.attachment_key
                    ):
                        for key in (
                            "attachment_key",
                            "attachment_doi",
                            "attachment_title",
                            "filename",
                            "local_file",
                            "sha256",
                            "pages",
                        ):
                            other.data.pop(key, None)
            if patch.use_attachment_identity:
                identity_state = states.get(str(d.get("attachment_key") or ""))
                if identity_state is None:
                    raise HTTPException(422, "请先绑定附件")
                if identity_state.get("title"):
                    d["title"] = identity_state["title"]
                if identity_state.get("doi_normalized"):
                    d["doi_normalized"] = identity_state["doi_normalized"]
                if identity_state.get("authors"):
                    d["authors"] = identity_state["authors"]
                if identity_state.get("year"):
                    d["year"] = identity_state["year"]

            # Recompute every item because batch-level duplicates can change with one edit.
            for row in items:
                row.data.pop("error", None)
                row.data.pop("retryable", None)
                refresh_identity(row.data, states)
            async with self.db.sessionmaker() as db:
                docs = (
                    await db.execute(
                        select(
                            Doc.id,
                            Doc.title,
                            Doc.file_sha256,
                            Doc.pmid,
                            Doc.doi_normalized,
                            Doc.content_scope,
                            Doc.is_deleted,
                            Doc.pmcid,
                        )
                    )
                ).all()
            await run_blocking(preview, [i.data for i in items], list(docs))
            attachments = public_attachments(state_list, [i.data for i in items])
            b.data["attachments"] = attachments
            for row in items:
                row.data["available_attachments"] = attachments
            summary = {
                status.lower(): sum(r.data["preview_status"] == status for r in items)
                for status in PREVIEWS
            }
            b.data["summary"] = dict(total=len(items), **summary)
            await self.save(b, *items)
            return self.view(b, items)

    async def submit(self, owner: int, uid: str, req: SubmitBatch | None) -> Row:
        async with self.lock:
            b = await self.get(uid, owner)
            check(
                b.expires_at > now_mysql_naive()
                and (b.status == "PREVIEW" if req else b.status in {"FAILED", "COMPLETED"}),
                "当前任务不可提交",
                409,
            )
            items = await self.items(uid)
            if req:
                selected = {v.item_id: v for v in req.items}
                check(
                    len(selected) == len(req.items) and set(selected) <= {i.item_id for i in items},
                    "条目编号错误",
                )
                b.data.update(req.model_dump(exclude={"items"}))
            blocked_identity = False
            for item in items:
                d = item.data
                if req:
                    sel = selected.get(item.item_id)
                    d["selected"] = bool(sel and sel.selected)
                    if not sel or not sel.selected:
                        item.status = "UNSELECTED"
                        continue
                    status = d["preview_status"]
                    if d.get("identity_conflict"):
                        # Hard stop for this item even with confirm_attachment=True.
                        # Other selected items continue; a batch is not aborted wholesale.
                        item.status = "SKIPPED"
                        d["error"] = "附件身份冲突，未导入"
                        blocked_identity = True
                        continue
                    check(
                        status != "NEEDS_CONFIRM" or sel.confirm_attachment,
                        "请先核对附件身份",
                    )
                    check(
                        status not in {"UPGRADABLE_ABSTRACT", "UPGRADABLE_METADATA"}
                        or sel.allow_upgrade,
                        "请确认内容升级",
                    )
                    if status in REJECT:
                        item.status = "SKIPPED"
                        d.setdefault("error", "重复或无效文献")
                        continue
                    d.update(sel.model_dump(exclude_none=True, exclude={"item_id"}))
                    if isinstance(d.get("authors"), str):
                        d["authors"] = [d["authors"]]
                elif not (
                    item.status == "FAILED" or item.status == "SKIPPED" and d.get("retryable")
                ):
                    continue
                d.update(error="", retryable=False)
                item.status = "QUEUED"
            if not any(i.status == "QUEUED" for i in items) and blocked_identity:
                raise HTTPException(422, "所选条目存在身份冲突，未导入")
            check(any(i.status == "QUEUED" for i in items), "没有可导入的条目", 409)
            b.status = "QUEUED"
            self.counts(b, items)
            await self.save(b, *items)
            self.schedule(uid)
            return self.view(b, items)

    def counts(self, b: Batch, items: list[Item]) -> None:
        n = 0
        for state in ("IMPORTED", "UPGRADED", "SKIPPED", "FAILED"):
            count = sum(i.status == state for i in items)
            b.data[state.lower() + "_count"] = count
            n += count
        b.data["completed_items"] = n

    async def one(self, b: Batch, d: Row) -> str:
        if d.get("recovering"):
            async with self.db.sessionmaker() as db:
                docs = await db.scalars(select(Doc).where(Doc.import_batch_id == b.uid))
                for doc in docs:
                    if (
                        doc.file_sha256 == d.get("sha256")
                        or (doc.pmid and doc.pmid == d.get("pmid"))
                        or (doc.doi_normalized and doc.doi_normalized == d.get("doi_normalized"))
                    ):
                        d.update(
                            doc_id=doc.id,
                            content_scope=doc.content_scope,
                            fulltext_source_channel=doc.fulltext_source_channel,
                        )
                        return (
                            "UPGRADED"
                            if d["preview_status"] == "UPGRADABLE_ABSTRACT"
                            else "IMPORTED"
                        )
        mode = b.data["import_mode"]
        title = d.get("title") or ""
        pmid = d.get("pmid")
        doi = d.get("doi_normalized")
        content = ""
        scope = "FULL_TEXT"
        sha = None
        d.update(
            fulltext_license="",
            fulltext_source_channel="",
            fulltext_source_url="",
            fulltext_reason="",
            fulltext_reason_code="",
            downgraded=False,
        )
        if d.get("local_file") and mode != "ABSTRACT_ONLY":
            path = self.folder(b.uid) / d["local_file"]
            sha = d["sha256"]
            if await run_blocking(digest, path) != sha:
                raise ValueError
            async with self.parse_slots:
                content = await run_blocking(pdf_text, path, self.s)
            if (
                len(canonical(content)) < 20
                or content.strip().lower().startswith("abstract")
                and len(content) < 500
            ):
                raise ValueError
            d["fulltext_source_channel"] = "LOCAL_PDF"
        else:
            abstract = ""
            pmcid = None
            if b.data["enrich_missing_fulltext"]:
                client = PubMedClient(self.s, self.transport)
                if not pmid and doi:
                    ids = await client.resolve({"doi": doi})
                    if len(ids) == 1:
                        pmid = ids[0]
                if pmid:
                    articles = await client.efetch_pubmed([pmid])
                    if articles:
                        article = articles[0]
                        if doi and article.doi_normalized and doi != article.doi_normalized:
                            d["error"] = "文献标识不一致"
                            return "SKIPPED"
                        title = title or article.title
                        doi = doi or article.doi_normalized
                        abstract = article.abstract.strip()
                        pmcid = article.pmcid
                        d.update(
                            doi_normalized=doi,
                            pmcid=pmcid,
                            pmid=pmid,
                            title=title,
                            year=d.get("year") or article.year,
                            authors=d.get("authors") or article.authors,
                            journal=d.get("journal") or article.journal,
                        )
                    if mode != "ABSTRACT_ONLY":
                        full = await acquire(
                            client,
                            PubMedVerifyItem(
                                pmid=pmid, pmcid=pmcid, title=title, doi_normalized=doi
                            ),
                        )
                        d.update(
                            fulltext_source_channel=full.source_channel,
                            fulltext_source_url=full.source_url,
                            fulltext_license=full.license,
                            fulltext_reason_code=full.reason_code,
                            fulltext_reason="" if full.available else full.reason_message,
                            retryable=full.retryable,
                        )
                        content = full.text
            if not content:
                if not d["fulltext_reason"]:
                    d.update(
                        fulltext_reason="无可用附件或摘要",
                        fulltext_reason_code="SOURCE_UNAVAILABLE",
                    )
                if (
                    mode == "FULLTEXT_ONLY"
                    or mode == "ABSTRACT_ONLY"
                    and not abstract
                    or d["preview_status"] == "UPGRADABLE_ABSTRACT"
                ):
                    d["error"] = d["fulltext_reason"]
                    return "SKIPPED"
                scope = "ABSTRACT_ONLY" if abstract else "METADATA_ONLY"
                content = abstract
                d["downgraded"] = mode != "ABSTRACT_ONLY"
                if not d["downgraded"]:
                    d.update(fulltext_reason="", fulltext_reason_code="")
        if not title.strip():
            d["error"] = "请补充文献标题"
            return "SKIPPED"
        meta = DocumentMetadata(
            title=title[:512],
            title_zh=d.get("title_zh", ""),
            collection_name=d.get("collection_name", "") if b.data["preserve_collection"] else "",
            pmid=pmid,
            pmcid=d.get("pmcid"),
            doi_or_ref=doi or "",
            year=d.get("year", 0),
            authors=d.get("authors"),
            journal=d.get("journal", ""),
            source_type=d["source_type"],
            evidence_level=d["evidence_level"],
            wound_tags=d["wound_tags"],
            content_scope=scope,
            import_batch_id=b.uid,
            fulltext_license=d["fulltext_license"],
            fulltext_source_url=d["fulltext_source_url"],
            fulltext_source_channel=d["fulltext_source_channel"],
        )
        async with self.db.sessionmaker() as db:
            outcome = await ingest_document(
                db,
                filename="article.txt",
                content_bytes=content.encode(),
                metadata=meta,
                settings=self.s,
                operator=TokenPayload(b.owner, "", b.data["_name"], UserRole.DOCTOR, None),
                original_sha256=sha,
                allow_content_upgrade=d.get("allow_upgrade", False),
                defer_bm25_sync=True,
                defer_vector_index=True,
            )
            d.update(doc_id=outcome.doc_id, content_scope=outcome.content_scope)
            if outcome.deduplicated:
                d["error"] = "该文献已存在"
                return "SKIPPED"
            return "UPGRADED" if outcome.upgraded else "IMPORTED"

    async def flush(self, items: list[Item]) -> None:
        async with self.db.sessionmaker() as db:
            await get_bm25_index(self.s).sync_from_db(db, release_reads=True)
            if self.s.rag_hybrid_enabled:
                for i in items:
                    if i.data.get("doc_id") and i.status in {"IMPORTED", "UPGRADED", "SKIPPED"}:
                        await reindex_document_vectors(
                            db, i.data["doc_id"], settings=self.s, transport=self.transport
                        )

    def schedule(self, uid: str) -> None:
        task = asyncio.create_task(self.guarded_run(uid))
        self.tasks[uid] = task
        task.add_done_callback(
            lambda t: self.tasks.pop(uid, None) if self.tasks.get(uid) == t else None
        )

    async def guarded_run(self, uid: str) -> None:
        try:
            await self.run(uid)
        except Exception as exc:
            structlog.get_logger().error("batch_interrupted", kind=type(exc).__name__)
            async with self.db.sessionmaker() as db:
                b = await db.get(Batch, uid)
                if b and b.status in ACTIVE:
                    b.status = "FAILED"
                    b.data = {**b.data, "error": "批次处理异常，请重试"}
                    for item in await self.items(uid):
                        if item.status in ACTIVE:
                            item.status = "FAILED"
                            item.data = {**item.data, "retryable": True, "recovering": True}
                            db.add(item)
                    await db.commit()

    async def run(self, uid: str) -> None:
        async with self.worker:
            async with self.db.sessionmaker() as db:
                b = await db.get(Batch, uid)
            if not b or b.status not in ACTIVE:
                return
            items = await self.items(uid)
            pending = []
            b.status = "RUNNING"
            await self.save(b)
            for i in items:
                if i.status in {"IMPORTED", "UPGRADED"}:
                    pending.append(i)
                if i.status not in ACTIVE:
                    continue
                if self.stopping:
                    return
                i.status = "RUNNING"
                await self.save(b, i)
                try:
                    i.status = await self.one(b, i.data)
                except Exception as exc:
                    structlog.get_logger().warning(
                        "batch_item_failed", item_id=i.item_id, kind=type(exc).__name__
                    )
                    i.data.update(error="文献处理失败，请核对文件或稍后重试", retryable=True)
                    i.status = "FAILED"
                self.counts(b, items)
                await self.save(b, i)
                pending.append(i)
                if len(pending) >= self.s.rag_batch_bm25_flush_interval:
                    await self.flush(pending)
                    pending.clear()
            if pending:
                await self.flush(pending)
            b.status = "FAILED" if b.data["failed_count"] else "COMPLETED"
            await self.save(b)
            if b.status == "COMPLETED":
                await self.clean(uid)

    async def cancel(self, owner: int, uid: str) -> Row:
        async with self.lock:
            b = await self.get(uid, owner)
            check(b.status in ACTIVE | {"PREVIEW", "UPLOADING", "FAILED"}, "当前任务不能取消", 409)
            if task := self.tasks.get(uid):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                b = await self.get(uid, owner)
            b.status = "CANCELLED"
            items = await self.items(uid)
            for i in items:
                if i.status in ACTIVE:
                    i.status = "CANCELLED"
            await self.save(b, *items)
            await self.clean(uid)
            if any(i.status in {"IMPORTED", "UPGRADED"} for i in items):
                await self.flush(items)
            return self.view(b, items)

    async def recover(self) -> None:
        async with self.db.sessionmaker() as db:
            batches = list(await db.scalars(select(Batch)))
        for b in batches:
            if b.expires_at <= now_mysql_naive():
                if b.status not in {"COMPLETED", "CANCELLED"}:
                    b.status = "EXPIRED"
                    await self.save(b)
                await self.clean(b.uid)
            elif b.status in ACTIVE:
                items = await self.items(b.uid)
                for i in items:
                    if i.status == "RUNNING":
                        i.data["recovering"] = True
                        i.status = "QUEUED"
                b.status = "QUEUED"
                await self.save(b, *items)
                self.schedule(b.uid)
            elif b.status == "PARSING":
                b.status = "UPLOADING"
                await self.save(b)
            elif b.status in {"CANCELLED", "COMPLETED"}:
                await self.clean(b.uid)

    async def close(self) -> None:
        self.stopping = True
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
