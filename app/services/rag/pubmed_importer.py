"""Search enrichment and bounded, independently committed PubMed imports."""

import asyncio
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.core.security import TokenPayload
from app.models import KnowledgeDoc
from app.services.rag.ingestion import DocumentMetadata, ingest_document
from app.services.rag.jobs import RagJobs
from app.services.rag.pubmed_classifier import classify
from app.services.rag.pubmed_client import PubMedClient, PubMedError
from app.services.rag.pubmed_query import links, translate_query
from app.services.rag.schemas import (
    PubMedArticle,
    PubMedHit,
    PubMedImportItem,
    PubMedJob,
    PubMedProgress,
    PubMedResults,
    PubMedSearch,
    RagProgress,
)


async def _supplement(
    client: PubMedClient, articles: list[PubMedArticle], convert: bool = False
) -> None:
    missing = [a.pmid for a in articles if not a.pmcid]
    if not missing:
        return
    try:
        found = await client.elink_pmc(missing)
    except PubMedError:
        found = {}
    for a in articles:
        if not a.pmcid:
            a.pmcid = found.get(a.pmid)
            if not a.pmcid and convert:
                try:
                    for row in await client.convert_ids([a.pmid]):
                        if str(row.get("pmid")) == a.pmid:
                            a.pmcid = row.get("pmcid")
                except (PubMedError, KeyError, TypeError, AttributeError):
                    pass


async def search(session: AsyncSession, client: PubMedClient, req: PubMedSearch) -> PubMedResults:
    preview = await translate_query(
        req.translated_query or req.query,
        client.settings,
        use_ai=req.use_ai,
        transport=client.transport,
    )
    term = preview.translated_query
    if not term or (req.year_from and req.year_to and req.year_from > req.year_to):
        raise ValueError("请核对检索式和年份")
    offset = (req.page - 1) * req.page_size
    if preview.direct_identifiers:
        ids = await client.resolve(preview.direct_identifiers)
        total = len(ids)
        ids = ids[offset : offset + req.page_size]
    else:
        data = await client.esearch(
            term,
            sort=req.sort,
            retstart=offset,
            retmax=req.page_size,
            year_from=req.year_from,
            year_to=req.year_to,
            pub_types=req.study_types,
            fulltext_only=req.fulltext_only,
        )
        ids, total, term = data["pmids"], data["total"], data["translated_query"]
    result = PubMedResults(
        total=total, page=req.page, page_size=req.page_size, translated_query=term, items=[]
    )
    if not ids:
        return result
    articles = await client.efetch_pubmed(ids)
    missing = [uid for uid in ids if not any(uid == a.pmid for a in articles)]
    if missing:
        articles.extend(await client.esummary(missing))
    await _supplement(client, articles)
    d = KnowledgeDoc
    keys = ("pmid", "doi_normalized", "pmcid")
    rows = await session.execute(
        select(d.id, d.pmid, d.doi_normalized, d.pmcid, d.content_scope, d.is_deleted)
        .where(
            or_(
                *(
                    getattr(d, k).in_([getattr(a, k) for a in articles if getattr(a, k)])
                    for k in keys
                )
            )
        )
        .order_by(d.id)
    )
    local: dict[tuple[str, str], Any] = {}
    for row in rows:
        for key in keys:
            if value := getattr(row, key):
                local.setdefault((key, value), row)
    for a in sorted(articles, key=lambda article: ids.index(article.pmid)):
        urls = links(a.pmid, a.pmcid, a.doi_normalized)
        hit = PubMedHit(
            **a.model_dump(),
            **classify(a).model_dump(),
            **urls,
            fulltext_available=bool(urls["pmc_url"]),
        )
        for key in keys:
            if doc := local.get((key, getattr(a, key))):
                hit.local_doc_id = doc.id
                hit.local_content_scope = doc.content_scope
                hit.local_status = (
                    "IN_TRASH"
                    if doc.is_deleted
                    else (
                        "UPGRADABLE_ABSTRACT"
                        if doc.content_scope == "ABSTRACT_ONLY" and hit.fulltext_available
                        else "IN_LIBRARY"
                    )
                )
                break
        result.items.append(hit)
    return result


async def _one(
    db: DatabaseManager,
    client: PubMedClient,
    item: PubMedProgress,
    batch: str,
    operator: TokenPayload,
) -> None:
    articles = await client.efetch_pubmed([item.pmid])
    if not articles or not articles[0].title:
        raise PubMedError()
    a = articles[0]
    await _supplement(client, [a], True)
    full = await client.fetch_pmc_fulltext(a.pmcid) if a.pmcid else None
    scope = "FULL_TEXT" if full else "ABSTRACT_ONLY" if a.abstract else "METADATA_ONLY"
    suggestion = classify(a)
    meta = DocumentMetadata(
        title=a.title[:512],
        source_type=item.source_type or suggestion.suggested_source_type,
        evidence_level=item.evidence_level or suggestion.suggested_evidence_level,
        wound_tags=item.wound_tags
        if item.wound_tags is not None
        else suggestion.suggested_wound_tags,
        source_origin="PUBMED_API",
        external_id="PUBMED:" + a.pmid,
        pmid=a.pmid,
        pmcid=a.pmcid,
        doi_or_ref=a.doi_normalized or "PMID:" + a.pmid,
        content_scope=scope,
        year=a.year,
        authors=a.authors,
        journal=a.journal,
        publication_types=a.publication_types,
        mesh_terms=a.mesh_terms,
        fulltext_license=full[1] if full else "",
        import_batch_id=batch,
    )
    async with db.sessionmaker() as session:
        outcome = await ingest_document(
            session,
            filename=f"{a.pmid}.md",
            content_bytes=(full[0] if full else a.abstract).encode(),
            metadata=meta,
            settings=client.settings,
            operator=operator,
            transport=client.transport,
            allow_content_upgrade=item.allow_content_upgrade,
        )
        item.doc_id = outcome.doc_id
        item.content_scope = outcome.content_scope
        item.fulltext_license = (
            await session.scalar(
                select(KnowledgeDoc.fulltext_license).where(KnowledgeDoc.id == item.doc_id)
            )
            or ""
        )
        item.status = (
            "IN_TRASH"
            if outcome.in_trash
            else "DUPLICATE"
            if outcome.deduplicated
            else "UPGRADED"
            if outcome.upgraded
            else "IMPORTED"
        )


class PubMedBatches:
    def __init__(self, jobs: RagJobs):
        self.jobs = jobs
        self.recent: dict[str, PubMedJob] = {}

    async def submit(
        self,
        items: list[PubMedImportItem],
        db: DatabaseManager,
        operator: TokenPayload,
        client: PubMedClient,
        background: bool,
    ) -> PubMedJob:
        done = asyncio.Event()
        batch = PubMedJob(
            job_id="",
            import_batch_id=uuid4().hex,
            total=len(items),
            items=[
                PubMedProgress(**item.model_dump(include=set(PubMedImportItem.model_fields)))
                for item in items
            ],
        )

        async def work(progress: RagProgress) -> None:
            batch.status = "FETCHING"
            for item in batch.items:
                item.status = "FETCHING"
                try:
                    await _one(db, client, item, batch.import_batch_id, operator)
                except Exception:
                    item.error = "导入失败，请核对 PMID 或稍后重试"
                    item.status = "FAILED"
                    batch.failed += 1
                batch.completed += 1
            batch.status = "FAILED" if batch.failed else "COMPLETED"

        def finish() -> None:
            # A queued task may be cancelled before acquiring a worker slot.
            for item in batch.items:
                if item.status in {"QUEUED", "FETCHING"}:
                    item.status = "FAILED"
                    item.error = "任务中断，可重试"
                    batch.status = "FAILED"
                    batch.failed += 1
                    batch.completed += 1
            done.set()

        job_id = self.jobs.submit(work, on_done=finish).job_id
        assert job_id
        batch.job_id = job_id
        self.recent[batch.job_id] = batch
        if len(self.recent) > 200:
            oldest = next(k for k, v in self.recent.items() if v.status in {"COMPLETED", "FAILED"})
            del self.recent[oldest]
        if not background:
            await done.wait()
        return batch.model_copy(deep=True)
