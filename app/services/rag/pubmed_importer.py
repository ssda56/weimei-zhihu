"""Search enrichment and bounded, independently committed PubMed imports."""

import asyncio
from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.core.security import TokenPayload
from app.models import KnowledgeDoc
from app.services.rag.fulltext_fetcher import acquire, cached
from app.services.rag.ingestion import DocumentMetadata, ingest_document
from app.services.rag.jobs import RagJobs
from app.services.rag.pubmed_classifier import classify
from app.services.rag.pubmed_client import (
    FulltextFetchResult,
    PubMedClient,
    PubMedError,
    _result,
)
from app.services.rag.pubmed_query import links, translate_query
from app.services.rag.schemas import (
    FulltextChannel,
    FulltextStatus,
    PubMedArticle,
    PubMedFulltextCheck,
    PubMedHit,
    PubMedImportItem,
    PubMedJob,
    PubMedProgress,
    PubMedResults,
    PubMedSearch,
    PubMedVerifyItem,
    RagProgress,
    VerifyStrategy,
)


async def _enrich_pmcid(
    client: PubMedClient,
    records: Sequence[PubMedArticle | PubMedVerifyItem],
    *,
    convert: bool = True,
) -> None:
    """Best-effort PMCID completion shared by search, verification and import.

    Every path first asks PubMed LinkOut for missing PMCID and may fall back to the
    NCBI ID Converter. Failure never turns a PMCID-less paper into a hard error:
    acquisition can still use the Europe PMC and publisher channels.
    """
    missing = [record for record in records if not record.pmcid]
    if not missing:
        return
    pmids = list(dict.fromkeys(record.pmid for record in missing))
    found: dict[str, str] = {}
    try:
        found = await client.elink_pmc(pmids)
    except Exception:
        found = {}
    for record in missing:
        if pmcid := found.get(record.pmid):
            record.pmcid = pmcid
    remaining = [record for record in missing if not record.pmcid]
    if not convert or not remaining:
        return
    try:
        rows = await client.convert_ids([record.pmid for record in remaining])
    except Exception:
        return
    by_pmid: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pmid = str(row.get("pmid") or "")
        pmcid = str(row.get("pmcid") or "")
        if pmid and pmcid.startswith("PMC"):
            by_pmid[pmid] = pmcid
    for record in remaining:
        if pmcid := by_pmid.get(record.pmid):
            record.pmcid = pmcid


async def _supplement(
    client: PubMedClient, articles: list[PubMedArticle], convert: bool = False
) -> None:
    """Backward-compatible wrapper for the shared PMCID enrichment helper."""
    await _enrich_pmcid(client, articles, convert=convert)


def _candidate(a: PubMedArticle) -> PubMedVerifyItem:
    return PubMedVerifyItem(
        pmid=a.pmid,
        pmcid=a.pmcid,
        title=a.title[:4096],
        doi_normalized=a.doi_normalized,
        has_abstract=bool(a.abstract.strip()),
    )


def _check(
    item: PubMedVerifyItem, result: FulltextFetchResult | None, complete: bool
) -> PubMedFulltextCheck:
    urls = links(item.pmid, item.pmcid, item.doi_normalized)
    candidate = bool(urls["pmc_url"] or urls["doi_url"])
    if not candidate and result is None:
        result = _result("SOURCE_UNAVAILABLE")
    status: FulltextStatus
    if result and result.available:
        status = "VERIFIED"
    elif (result and result.retryable) or (
        candidate and not complete and not (result and result.license_blocked)
    ):
        status = "UNVERIFIED"
    else:
        status = "ABSTRACT_ONLY" if item.has_abstract else "METADATA_ONLY"
    return PubMedFulltextCheck(
        pmid=item.pmid,
        pmcid=item.pmcid,
        fulltext_available=status in {"VERIFIED", "UNVERIFIED"},
        fulltext_status=status,
        can_deep_verify=status == "UNVERIFIED",
        fulltext_license=result.license if result else "",
        fulltext_source_channel=result.source_channel if result else "",
        fulltext_source_url=result.source_url if result else "",
        fulltext_reason_code=result.reason_code if result else "",
        fulltext_reason=result.reason_message if result else "",
        retryable=result.retryable if result else False,
    )


async def verify_fulltext_availability(
    client: PubMedClient, items: list[PubMedVerifyItem], strategy: VerifyStrategy = "PMC_ONLY"
) -> list[PubMedFulltextCheck]:
    limit = asyncio.Semaphore(2)
    enriched = [item.model_copy() for item in items]
    await _enrich_pmcid(client, enriched)

    async def verify(item: PubMedVerifyItem) -> PubMedFulltextCheck:
        async with limit:
            return _check(item, await acquire(client, item, strategy), strategy == "ALL_CHANNELS")

    return list(await asyncio.gather(*(verify(item) for item in enriched)))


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
    await _enrich_pmcid(client, articles)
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
        candidate = _candidate(a)
        check = _check(candidate, *cached(client, candidate))
        hit = PubMedHit(
            **a.model_dump(exclude={"pmid", "pmcid"}),
            **classify(a).model_dump(),
            **urls,
            **check.model_dump(),
        )
        for key in keys:
            if doc := local.get((key, getattr(a, key))):
                hit.local_doc_id = doc.id
                hit.local_content_scope = doc.content_scope
                if doc.is_deleted:
                    hit.local_status = "IN_TRASH"
                elif doc.content_scope == "ABSTRACT_ONLY" and hit.fulltext_available:
                    hit.local_status = "UPGRADABLE_ABSTRACT"
                elif doc.content_scope == "METADATA_ONLY" and (
                    hit.fulltext_available or bool(hit.abstract.strip())
                ):
                    hit.local_status = "UPGRADABLE_METADATA"
                else:
                    hit.local_status = "IN_LIBRARY"
                break
        result.items.append(hit)
    result.items.sort(key=lambda hit: hit.fulltext_status != "VERIFIED")
    return result


async def _one(
    db: DatabaseManager,
    client: PubMedClient,
    item: PubMedProgress,
    batch: str,
    operator: TokenPayload,
    *,
    single: bool,
) -> None:
    articles = await client.efetch_pubmed([item.pmid])
    if not articles or not articles[0].title:
        raise PubMedError()
    a = articles[0]
    await _enrich_pmcid(client, [a])
    abstract_only = item.import_mode == "ABSTRACT_ONLY"
    full = _result("INCOMPLETE_CONTENT") if abstract_only else await acquire(client, _candidate(a))
    scope = (
        "FULL_TEXT"
        if full.available
        else "ABSTRACT_ONLY"
        if a.abstract.strip()
        else "METADATA_ONLY"
    )
    if not full.available and (not abstract_only or scope == "METADATA_ONLY"):
        item.fulltext_reason_code = full.reason_code
        item.fulltext_reason = "文献无有效摘要" if abstract_only else full.reason_message
        item.retryable = full.retryable
        skip = item.import_mode == "FULLTEXT_ONLY" or abstract_only
        structlog.get_logger().info(
            "pubmed_fulltext_unavailable",
            pmid=a.pmid,
            scope="SKIPPED" if skip else scope,
            reason_code=full.reason_code,
        )
        if skip:
            item.status = "SKIPPED"
            return
        item.downgraded = True
    elif full.available:
        item.fulltext_reason_code = "OK"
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
        fulltext_license=full.license,
        fulltext_source_channel=full.source_channel,
        fulltext_source_url=full.source_url,
        import_batch_id=batch,
    )
    async with db.sessionmaker() as session:
        outcome = await ingest_document(
            session,
            filename=f"{a.pmid}.md",
            content_bytes=(full.text if full.available else a.abstract).encode(),
            metadata=meta,
            settings=client.settings,
            operator=operator,
            transport=client.transport,
            allow_content_upgrade=single and item.allow_content_upgrade,
        )
        item.doc_id = outcome.doc_id
        item.content_scope = outcome.content_scope
        doc = await session.get(KnowledgeDoc, item.doc_id)
        if doc:
            item.fulltext_license = doc.fulltext_license
            item.fulltext_source_channel = cast(FulltextChannel, doc.fulltext_source_channel)
            item.fulltext_source_url = doc.fulltext_source_url
            if doc.content_scope == "FULL_TEXT":
                item.downgraded = False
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
                    await _one(
                        db, client, item, batch.import_batch_id, operator, single=len(items) == 1
                    )
                except Exception:
                    structlog.get_logger().warning(
                        "pubmed_import_failed",
                        pmid=item.pmid,
                        reason_code=item.fulltext_reason_code,
                    )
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
