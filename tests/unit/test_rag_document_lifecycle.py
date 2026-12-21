"""Offline lifecycle regressions using FK-enforced SQLite and embedded Qdrant."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import func, select

from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import (
    AiMessage,
    AiReport,
    AiSession,
    KnowledgeAuditLog,
    KnowledgeChunk,
    KnowledgeDoc,
    User,
    Wound,
)
from app.services.ai.orchestrator import (
    generate_and_persist_report,
    list_user_ai_sessions,
    list_wound_reports,
    stream_verified_chat_sse,
)
from app.services.rag import (
    DocumentMetadata,
    batch_soft_delete_documents,
    cleanup_pending_vectors,
    ingest_document,
    normalize_doi,
    permanent_delete_document,
    reindex_document_vectors,
    reindex_missing_vectors,
    restore_document,
    retrieve_evidence,
    soft_delete_document,
)
from app.services.rag.bm25_index import MedicalBM25Index, get_bm25_index
from app.services.rag.operations import child_ids
from app.services.rag.vector_store import get_vector_store
from app.services.seed_service import seed_demo_data_if_empty

doctor = TokenPayload(1, "dr", "医生", UserRole.DOCTOR, None)


@pytest.fixture
async def db(db_manager):
    async with db_manager.sessionmaker() as session:
        session.add(
            User(id=1, username="dr", full_name="医生", role="DOCTOR", password_hash="offline")
        )
        await session.commit()
        yield session


@pytest.fixture
def hybrid(test_settings, tmp_path):
    return test_settings.model_copy(
        update=dict(
            embedding_api_key="offline",
            embedding_base_url="https://mock.invalid/v1",
            qdrant_local_path=tmp_path,
            qdrant_url=None,
            rerank_api_key="offline",
            rerank_base_url="https://mock.invalid/rerank",
        )
    )


@pytest.fixture
def requests_seen():
    return []


@pytest.fixture
def transport(requests_seen):
    def respond(request):
        data = json.loads(request.content)["input"]
        if request.url.path == "/rerank":
            requests_seen.extend(data["documents"])
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": i, "relevance_score": 0.99}
                        for i, _ in enumerate(data["documents"])
                    ]
                },
            )
        return httpx.Response(
            200, json={"data": [{"index": i, "embedding": [1.0, 0.1]} for i, _ in enumerate(data)]}
        )

    return httpx.MockTransport(respond)


async def put(db, settings, body, transport=None, **kw):
    return await ingest_document(
        db,
        filename="test.md",
        content_bytes=body.encode(),
        settings=settings,
        transport=transport,
        metadata=DocumentMetadata(title="文献", **kw),
    )


async def test_batch_workers_and_versions(db, test_settings):
    s = test_settings
    a = (await put(db, s, "慢性创面护理指南")).doc_id
    b = (await put(db, s, "换药清创规范")).doc_id
    worker = MedicalBM25Index()
    await worker.sync_from_db(db)
    before = worker._fingerprint
    doc = await db.get(KnowledgeDoc, a)
    ver = doc.content_version
    doc.vector_status = "FAILED"
    doc.vector_error = "offline"
    await db.commit()
    await worker.sync_from_db(db)
    assert worker._fingerprint == before and doc.content_version == ver
    idx = get_bm25_index(s)
    with patch.object(idx, "sync_from_db", wraps=idx.sync_from_db) as sync:
        result = await batch_soft_delete_documents(db, [a, b, b, 999], doctor, s)
        assert sync.await_count == 1
    assert result.deleted_ids == [a, b] and result.failed[0].doc_id == 999
    assert (await batch_soft_delete_documents(db, [a], doctor, s)).already_deleted_ids == [a]
    assert doc.status == "INDEXED" and doc.content_version > ver
    assert doc.deleted_at and doc.deleted_by_name == "医生"
    assert not await worker.sync_from_db(db)
    assert not await retrieve_evidence(db, query="创面", settings=s)
    assert await db.scalar(select(func.count()).select_from(KnowledgeAuditLog)) == 2
    ids = await child_ids(db, a)
    for _ in range(2):
        await restore_document(db, a, doctor, s)
    assert await child_ids(db, a) == ids
    assert await worker.sync_from_db(db) == 1
    assert (await retrieve_evidence(db, query="慢性创面护理", settings=s))[0].doc_id == a
    worker.close()


async def test_upgrade_dedup_and_cleanup(db, hybrid, transport, requests_seen, capsys):
    s = hybrid
    store = get_vector_store(s)
    meta = dict(
        pmid="789",
        external_id="PUBMED:789",
        source_origin="PUBMED_API",
        pmcid="PMC123",
        doi_or_ref="https://doi.org/10.1234/AbC",
        import_batch_id="b1",
    )
    assert normalize_doi("WEIMEI-EXP-2026-01") is None
    assert normalize_doi("http://dx.doi.org/10.1234/ABC") == "10.1234/abc"
    secret = "旧摘要禁止泄露敏感正文"
    a = await put(db, s, secret, transport, content_scope="ABSTRACT_ONLY", **meta)
    key = a.doc_id
    old = await child_ids(db, key)
    assert await store.get_existing_chunk_ids(old) == set(old)
    for match, fields in [
        ("pmid", dict(pmid="789")),
        ("external_id", dict(source_origin="PUBMED_API", external_id="PUBMED:789")),
        ("doi", dict(doi_or_ref="doi:10.1234/ABC")),
        ("pmcid", dict(pmcid="pmc123")),
    ]:
        dedup = await put(db, s, "另一摘要", transport, content_scope="ABSTRACT_ONLY", **fields)
        assert dedup.deduplicated and dedup.matched_by == match
    with patch.object(store, "delete_document_vectors", AsyncMock(return_value=False)):
        full = await put(db, s, "全文清创护理证据", transport, **meta)
    assert full.upgraded and full.doc_id == key and full.content_scope == "FULL_TEXT"
    new = await child_ids(db, key)
    assert set(old).isdisjoint(new)
    row = await db.scalar(select(KnowledgeAuditLog))
    assert row.action == "CONTENT_UPGRADE" and json.loads(row.pending_vector_chunk_ids_json) == old
    hits = await retrieve_evidence(db, settings=s, transport=transport, query="清创护理")
    assert hits and hits[0].chunk_id in new and "全文" in hits[0].parent_context
    assert secret not in requests_seen
    assert (await cleanup_pending_vectors(db, s)).cleaned == 1
    assert await store.get_existing_chunk_ids(old + new) == set(new)
    await put(db, s, "另一篇有效文献", transport)
    with patch.object(store, "delete_document_vectors", AsyncMock(return_value=False)):
        deleted = await soft_delete_document(db, key, doctor, s)
        assert deleted.vector_cleanup_pending
        assert (await soft_delete_document(db, key, doctor, s)) == deleted
        trash = await put(db, s, "再导入", transport, **meta)
        assert trash.in_trash and trash.matched_by == "pmid"
        requests_seen.clear()
        hits = await retrieve_evidence(db, settings=s, transport=transport, query="清创护理")
        assert hits and all(h.doc_id != key for h in hits)
        assert requests_seen == ["另一篇有效文献"]
    assert (await cleanup_pending_vectors(db, s)).cleaned == 1
    assert not await store.get_existing_chunk_ids(new)
    await restore_document(db, key, doctor, s, transport)
    assert await store.get_existing_chunk_ids(new) == set(new)
    with patch.object(store, "delete_document_vectors", AsyncMock(return_value=False)):
        await soft_delete_document(db, key, doctor, s)
        assert (await permanent_delete_document(db, key, doctor, s)).vector_cleanup_pending
    assert await db.get(KnowledgeDoc, key) is None
    assert not await db.scalar(select(KnowledgeChunk.id).where(KnowledgeChunk.doc_id == key))
    again = await put(db, s, "全文清创护理证据", transport, **meta)
    assert again.doc_id != key and not again.deduplicated
    assert (await cleanup_pending_vectors(db, s)).cleaned == 1
    assert not await store.get_existing_chunk_ids(new)
    assert await store.get_existing_chunk_ids(await child_ids(db, again.doc_id))
    assert secret not in capsys.readouterr().out


async def test_cancel(db, db_manager, test_settings, hybrid):
    key = (await put(db, test_settings, "清创护理" * 300)).doc_id
    started = asyncio.Event()
    finish = asyncio.Event()

    async def pause(req):
        started.set()
        await finish.wait()
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [1.0, 0.0]}
                    for i, _ in enumerate(json.loads(req.content)["input"])
                ]
            },
        )

    async with db_manager.sessionmaker() as other:
        work = asyncio.create_task(
            reindex_document_vectors(
                other, key, settings=hybrid, transport=httpx.MockTransport(pause)
            )
        )
        await asyncio.wait_for(started.wait(), 5)
        removal = asyncio.create_task(soft_delete_document(db, key, doctor, hybrid))
        await asyncio.sleep(0)
        finish.set()
        assert await work == "SKIPPED"
        assert (await removal).is_deleted
    assert (await reindex_missing_vectors(db, settings=hybrid, force=True)).total == 0
    assert not await get_vector_store(hybrid).get_existing_chunk_ids(await child_ids(db, key))
    await permanent_delete_document(db, key, doctor, hybrid)
    assert await reindex_document_vectors(db, key, settings=hybrid) == "SKIPPED"


async def test_routes_and_seed(db_manager, test_settings):
    s = test_settings
    await seed_demo_data_if_empty(db_manager, s)
    async with db_manager.sessionmaker() as session:
        await put(
            session,
            s,
            "导入测试",
            pmid="7654321",
            doi_or_ref="doi:10.1234/NeW",
            source_origin="PUBMED_API",
            import_batch_id="trial",
            content_scope="ABSTRACT_ONLY",
        )
    app = create_app(settings=s, db=db_manager)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
    ) as client:

        async def login(name, role):
            token = await client.post(
                "auth/login", json={"username": name, "password": f"Weimei{role}#2026"}
            )
            return {"Authorization": "Bearer " + token.json()["access_token"]}

        dr = await login("dr.lin", "Doctor")
        patient = await login("patient.li", "Patient")
        root = "rag/documents"
        docs = (await client.get(root, headers=patient)).json()
        seeds = [d["id"] for d in docs if d["source_origin"] == "SEED_BUILTIN"]
        assert len(seeds) == 5
        for q in ("7654321", "10.1234/new", "文献"):
            page = (
                await client.get(
                    root,
                    headers=dr,
                    params=dict(
                        page=1,
                        page_size=1,
                        q=q,
                        source_origin="PUBMED_API",
                        content_scope="ABSTRACT_ONLY",
                        import_batch_id="trial",
                    ),
                )
            ).json()
            assert (
                page["total"] == 1
                and page["active_count"] == 6
                and page["items"][0]["chunk_count"] == 2
            )
        key = seeds[0]
        url = f"{root}/{key}"
        assert (await client.delete(url + "/permanent", headers=dr)).status_code == 409
        for method, path, data in [
            ("DELETE", url, None),
            ("GET", root + "/trash", None),
            ("POST", url + "/restore", None),
            ("POST", root + "/batch-delete", {"doc_ids": seeds[:2]}),
            ("DELETE", url + "/permanent", None),
            ("POST", "rag/vectors/cleanup", None),
        ]:
            assert (
                await client.request(method, path, headers=patient, json=data)
            ).status_code == 403
            res = await client.request(method, path, headers=dr, json=data)
            assert res.status_code == 200
            if method == "GET":
                assert res.json()["items"][0]["id"] == key and res.json()["trash_count"] == 1
        assert not await seed_demo_data_if_empty(db_manager, s)
        assert len((await client.get(root, headers=dr)).json()) == 4
        assert (await client.get(root + "/trash", headers=dr)).json()["total"] == 1
        assert (await client.delete(url, headers=dr)).status_code == 404
        for ids in ([], [0], [True], [2**63], [1] * 201):
            assert (
                await client.post(root + "/batch-delete", headers=dr, json={"doc_ids": ids})
            ).status_code == 422


async def test_historical_citations(db_manager, test_settings):
    s = test_settings
    await seed_demo_data_if_empty(db_manager, s)
    async with db_manager.sessionmaker() as session:
        user = await session.scalar(select(User).where(User.role == "DOCTOR"))
        op = TokenPayload(user.id, user.username, user.full_name, UserRole.DOCTOR, None)
        wound = await session.scalar(select(Wound))
        key = (
            await put(session, s, "糖尿病足清创指南摘要", pmid="543", content_scope="ABSTRACT_ONLY")
        ).doc_id
        ref = dict(
            doc_id=key,
            chunk_id=(await child_ids(session, key))[0],
            citation_id=1,
            title="标题",
            excerpt="原摘要",
            supported_assertions=["原结论"],
            source_type="SCI_PAPER",
            year=2025,
            doi_or_ref="ref",
            evidence_level="LEVEL_2",
        )
        snap = json.dumps([ref])
        report = AiReport(
            wound_id=wound.id,
            wound_stage="A",
            lacs_release_advice="",
            summary_md="原报告",
            model_used="offline",
            verification_status="partial",
            citations_json=snap,
        )
        message = AiMessage(
            role="assistant", content="原对话", citations_json=snap, verification_status="corrected"
        )
        chat = AiSession(user_id=user.id, wound_id=wound.id, messages=[message])
        session.add_all([chat, report])
        await session.commit()

        async def check(removed):
            reports = await list_wound_reports(session, wound.id)
            messages = await list_user_ai_sessions(session, user.id)
            for obj in (reports[0], messages[0].messages[0]):
                item = obj.model_dump()["citations"][0]
                assert item["source_removed"] is removed
                assert item["source_status_label"] == ("原文献已移出知识库" if removed else None)
                assert all(item[k] == v for k, v in ref.items())
            await session.refresh(report)
            await session.refresh(message)
            assert message.citations_json == report.citations_json == snap
            assert (report.summary_md, report.verification_status) == ("原报告", "partial")
            assert (message.content, message.verification_status) == ("原对话", "corrected")

        assert (await put(session, s, "糖尿病足清创指南全文", pmid="543")).upgraded
        await check(False)
        await soft_delete_document(session, key, op, s)
        await check(True)
        await permanent_delete_document(session, key, op, s)
        await check(True)
        fresh = await generate_and_persist_report(
            db_manager, session, wound=wound, doctor=op, settings=s
        )
        assert all(c["doc_id"] != key for c in fresh.model_dump()["citations"])
        events = [
            part
            async for part in stream_verified_chat_sse(
                db_manager, wound=wound, current_user=op, settings=s, question="糖尿病足如何清创？"
            )
        ]
        assert any("citations" in part for part in events)
        turns = await list_user_ai_sessions(session, user.id)
        assert turns[0].id != chat.id
        assert all(c["doc_id"] != key for m in turns[0].messages for c in m.citations)


async def test_atomic_rollback(db, test_settings):
    key = (await put(db, test_settings, "原子删除")).doc_id
    await soft_delete_document(db, key, doctor, test_settings)
    ids = await child_ids(db, key)
    with (
        patch.object(db, "commit", AsyncMock(side_effect=RuntimeError("rollback"))),
        pytest.raises(RuntimeError),
    ):
        await permanent_delete_document(db, key, doctor, test_settings)
    assert (await db.get(KnowledgeDoc, key)).is_deleted
    assert await child_ids(db, key) == ids
    assert list(await db.scalars(select(KnowledgeAuditLog.action))) == ["SOFT_DELETE"]


async def test_mysql_retrieval_isolation(db, test_settings):
    """Check connection options offline, without simulating InnoDB visibility."""
    with (
        patch.object(db, "get_bind") as bind,
        patch.object(db, "connection", new_callable=AsyncMock) as connection,
        patch.object(MedicalBM25Index, "sync_from_db", return_value=0),
    ):
        bind.return_value.dialect.name = "mysql"
        await retrieve_evidence(db, query="清创", settings=test_settings)
        connection.assert_awaited_once_with(execution_options={"isolation_level": "READ COMMITTED"})
        connection.reset_mock()
        async with db.begin():
            await retrieve_evidence(db, query="清创", settings=test_settings)
            connection.assert_not_awaited()
            assert db.in_transaction()


async def test_rerank_interleaving(db, hybrid, transport):
    key = (await put(db, hybrid, "生物膜清创", transport)).doc_id

    async def remove_during_rerank(query, candidates, settings, **kwargs):
        await soft_delete_document(db, key, doctor, settings)
        return candidates

    with patch(
        "app.services.rag.retriever._optional_rerank", side_effect=remove_during_rerank
    ) as mock:
        assert not await retrieve_evidence(db, query="生物膜", settings=hybrid, transport=transport)
        mock.assert_awaited_once()
    duplicate = await put(db, hybrid, "生物膜清创", transport)
    assert duplicate.in_trash and duplicate.matched_by == "sha256"
    assert duplicate.message == "该文献已存在于回收站，可直接恢复"


async def test_upgrade_rollback_and_opt_out(db, test_settings):
    key = (await put(db, test_settings, "原摘要", content_scope="ABSTRACT_ONLY", pmid="21")).doc_id
    ids = await child_ids(db, key)
    result = await ingest_document(
        db,
        filename="doc.md",
        content_bytes=b"full",
        metadata=DocumentMetadata(title="全文", pmid="21"),
        settings=test_settings,
        allow_content_upgrade=False,
    )
    assert result.deduplicated and not result.upgraded and result.content_scope == "ABSTRACT_ONLY"
    with (
        patch("app.services.rag.ingestion._insert_chunks", side_effect=RuntimeError("failed")),
        pytest.raises(RuntimeError),
    ):
        await put(db, test_settings, "新全文", pmid="21")
    assert await child_ids(db, key) == ids
    assert (await db.get(KnowledgeDoc, key)).content_scope == "ABSTRACT_ONLY"
    assert not await db.scalar(select(KnowledgeAuditLog.id))


async def test_failed_delete_sanitizes_errors(db, hybrid, transport):
    key = (await put(db, hybrid, "创面清创", transport)).doc_id
    store = get_vector_store(hybrid)
    with patch.object(store, "_call", side_effect=RuntimeError("secret-token")):
        assert (await soft_delete_document(db, key, doctor, hybrid)).vector_cleanup_pending
        assert "secret-token" not in store.last_error and "RuntimeError" in store.last_error
    assert (await cleanup_pending_vectors(db, hybrid)).cleaned == 1
    assert (await cleanup_pending_vectors(db, hybrid)).total == 0


async def test_p1_11_metadata_abstract_full_text_monotonic_upgrade_preserves_manual_data(
    db, test_settings
):
    import hashlib

    first = await ingest_document(
        db,
        filename="metadata.txt",
        content_bytes=b"unused card bytes",
        settings=test_settings,
        metadata=DocumentMetadata(
            title="Manual seed title",
            source_type="SOP",
            evidence_level="LEVEL_2",
            wound_tags=["LACS"],
            title_zh="人工维护标题",
            collection_name="人工合集",
            year=2019,
            pmid="918273645",
            doi_or_ref="10.5555/manual-one",
            content_scope="METADATA_ONLY",
        ),
    )
    key = first.doc_id
    old_chunks = await child_ids(db, key)
    assert first.content_scope == "METADATA_ONLY" and first.existing_content_scope is None
    upgrade_meta = DocumentMetadata(
        title="Replacement title",
        source_type="GUIDELINE",
        evidence_level="LEVEL_1A",
        wound_tags=["DIABETIC_FOOT"],
        title_zh="替换标题",
        collection_name="替换合集",
        year=2026,
        pmid="918273645",
        doi_or_ref="10.5555/manual-one",
        content_scope="ABSTRACT_ONLY",
        fulltext_license="CC BY",
        fulltext_source_channel="LOCAL_PDF",
        fulltext_source_url="https://example.invalid/manual-one",
    )
    abstract_bytes = "升级摘要 独有摘要升级标记alpha".encode()
    blocked = await ingest_document(
        db,
        filename="abstract.txt",
        content_bytes=abstract_bytes,
        settings=test_settings,
        metadata=upgrade_meta,
        allow_content_upgrade=False,
    )
    assert blocked.deduplicated and blocked.upgradable and not blocked.upgraded
    assert blocked.existing_content_scope == blocked.content_scope == "METADATA_ONLY"
    assert await child_ids(db, key) == old_chunks
    doc = await db.get(KnowledgeDoc, key, populate_existing=True)
    assert doc.content_scope == "METADATA_ONLY" and doc.title_zh == "人工维护标题"

    upgraded = await ingest_document(
        db,
        filename="abstract.txt",
        content_bytes=abstract_bytes,
        settings=test_settings,
        metadata=upgrade_meta,
        allow_content_upgrade=True,
    )
    assert upgraded.upgraded and not upgraded.deduplicated and upgraded.doc_id == key
    assert upgraded.existing_content_scope == "METADATA_ONLY"
    new_chunks = await child_ids(db, key)
    assert new_chunks and set(old_chunks).isdisjoint(new_chunks)
    doc = await db.get(KnowledgeDoc, key, populate_existing=True)
    assert doc.source_type == "SOP" and doc.evidence_level == "LEVEL_2"
    assert json.loads(doc.wound_tags_json) == ["LACS"]
    assert doc.title_zh == "人工维护标题" and doc.collection_name == "人工合集"
    assert doc.title == "Manual seed title" and doc.content_scope == "ABSTRACT_ONLY"
    assert doc.fulltext_license == "CC BY" and doc.fulltext_source_channel == "LOCAL_PDF"
    assert doc.fulltext_source_url == "https://example.invalid/manual-one"
    assert doc.file_sha256 == hashlib.sha256(abstract_bytes).hexdigest()
    hits = await retrieve_evidence(db, query="独有摘要升级标记", settings=test_settings)
    assert any(hit.doc_id == key for hit in hits)

    same = await ingest_document(
        db,
        filename="abstract.txt",
        content_bytes="同等级新摘要 unique-same".encode(),
        settings=test_settings,
        metadata=upgrade_meta,
        allow_content_upgrade=True,
    )
    assert same.deduplicated and not same.upgraded and not same.upgradable
    assert same.existing_content_scope == same.content_scope == "ABSTRACT_ONLY"
    lower = await ingest_document(
        db,
        filename="metadata.txt",
        content_bytes=b"lower",
        settings=test_settings,
        metadata=DocumentMetadata(title="lower", pmid="918273645", content_scope="METADATA_ONLY"),
        allow_content_upgrade=True,
    )
    assert lower.deduplicated and not lower.upgraded and not lower.upgradable
    assert lower.existing_content_scope == "ABSTRACT_ONLY"
    assert await child_ids(db, key) == new_chunks

    second = await ingest_document(
        db,
        filename="metadata.txt",
        content_bytes=b"unused",
        settings=test_settings,
        metadata=DocumentMetadata(
            title="Metadata only second", pmid="918273646", content_scope="METADATA_ONLY"
        ),
    )
    direct = await ingest_document(
        db,
        filename="full.md",
        content_bytes=b"Full text direct target body",
        settings=test_settings,
        metadata=DocumentMetadata(title="Full direct", pmid="918273646"),
        allow_content_upgrade=True,
    )
    assert direct.upgraded and direct.doc_id == second.doc_id
    assert direct.existing_content_scope == "METADATA_ONLY" and direct.content_scope == "FULL_TEXT"


async def test_p1_11_metadata_upgrade_failure_rolls_back_data_and_index(db, test_settings):
    initial = await ingest_document(
        db,
        filename="metadata.txt",
        content_bytes=b"unused",
        settings=test_settings,
        metadata=DocumentMetadata(
            title="Rollback metadata card 回滚索引标记",
            pmid="918273647",
            content_scope="METADATA_ONLY",
        ),
    )
    key = initial.doc_id
    old_chunks = await child_ids(db, key)
    with (
        patch("app.services.rag.ingestion._insert_chunks", side_effect=RuntimeError("failed")),
        pytest.raises(RuntimeError),
    ):
        await ingest_document(
            db,
            filename="abstract.txt",
            content_bytes=b"Should not persist abstract",
            settings=test_settings,
            metadata=DocumentMetadata(
                title="Abstract target", pmid="918273647", content_scope="ABSTRACT_ONLY"
            ),
            allow_content_upgrade=True,
        )
    doc = await db.get(KnowledgeDoc, key, populate_existing=True)
    assert doc.content_scope == "METADATA_ONLY" and await child_ids(db, key) == old_chunks
    assert doc.title.startswith("Rollback metadata card")
    hits = await retrieve_evidence(db, query="回滚索引标记", settings=test_settings)
    assert any(hit.doc_id == key for hit in hits)
    assert not await db.scalar(
        select(KnowledgeAuditLog.id).where(
            KnowledgeAuditLog.doc_id == key, KnowledgeAuditLog.action == "CONTENT_UPGRADE"
        )
    )


async def test_p1_11_metadata_upgrade_refreshes_bm25_and_vector_index(db, hybrid, transport):
    from app.services.rag.vector_store import get_vector_store

    first = await ingest_document(
        db,
        filename="metadata.txt",
        content_bytes=b"unused",
        settings=hybrid,
        transport=transport,
        metadata=DocumentMetadata(
            title="Vector metadata", pmid="918273648", content_scope="METADATA_ONLY"
        ),
    )
    key = first.doc_id
    old = await child_ids(db, key)
    store = get_vector_store(hybrid)
    assert await store.get_existing_chunk_ids(old) == set(old)
    upgraded = await ingest_document(
        db,
        filename="abstract.txt",
        content_bytes="新摘要 唯一索引升级标记".encode(),
        settings=hybrid,
        transport=transport,
        metadata=DocumentMetadata(
            title="Vector abstract", pmid="918273648", content_scope="ABSTRACT_ONLY"
        ),
        allow_content_upgrade=True,
    )
    assert upgraded.upgraded and upgraded.doc_id == key
    new = await child_ids(db, key)
    assert set(old).isdisjoint(new)
    assert await store.get_existing_chunk_ids(new) == set(new)
    hits = await retrieve_evidence(
        db, query="唯一索引升级标记", settings=hybrid, transport=transport
    )
    assert any(hit.doc_id == key and hit.chunk_id in new for hit in hits)
