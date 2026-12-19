"""Offline bilingual retrieval against real SQLite FTS5 and embedded Qdrant."""

import json
import re
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select
from test_ai_verifier_precision import gt as gt

from app.api.deps import get_current_user
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import Wound
from app.services.ai.intent_router import IntentPlan
from app.services.ai.orchestrator import _gather_three_way_evidence, _select_aligned_citation_ids
from app.services.ai.schemas import DraftClaim, StructuredClinicalDraft
from app.services.ai.verifier import verify_clinical_draft
from app.services.rag import (
    DocumentMetadata,
    ingest_document,
    retrieve_evidence,
    retrieve_evidence_detailed,
)
from app.services.rag.pubmed_query import (
    clear_retrieval_translation_cache,
    translate_retrieval_query,
)
from app.services.rag.vector_store import close_vector_stores
from app.services.seed_service import seed_demo_data_if_empty

FEVER = "The management of fever in children."
FOOT = "Diabetic foot ulcer debridement and wound healing."
OTHER = "Orbital mechanics of Saturn."


@pytest.fixture(autouse=True)
def reset():
    clear_retrieval_translation_cache()
    yield
    clear_retrieval_translation_cache()
    close_vector_stores()


@pytest.fixture
def ai(test_settings):
    return test_settings.model_copy(
        update=dict(ai_api_key="mock", ai_base_url="https://mock.invalid/v1")
    )


async def put(db, s, text, transport=None, **kw):
    return await ingest_document(
        db,
        settings=s,
        filename="paper.md",
        content_bytes=text.encode(),
        metadata=DocumentMetadata(title=text, **kw),
        transport=transport,
    )


@pytest.fixture
async def corpus(db_manager, test_settings):
    async with db_manager.sessionmaker() as db:
        for body in (FEVER, FOOT, OTHER, "Nanozyme activity.", "压疮纳米酶护理。"):
            await put(db, test_settings, body)
        yield db


def completion(value):
    return httpx.Response(200, json={"choices": [{"message": {"content": value}}]})


async def test_bilingual_bm25(corpus, ai, test_settings):
    calls = []

    def respond(req):
        data = json.loads(req.content)
        assert data["temperature"] == 0 and req.extensions["timeout"]["read"] == 15
        calls.append(data["messages"][1]["content"])
        return completion("fever")

    for q, source in (("发烧", "ai"), ("发热", "ai"), ("发烧", "cache"), ("fever", "none")):
        result = await retrieve_evidence_detailed(
            corpus, query=q, settings=ai, transport=httpx.MockTransport(respond)
        )
        assert result.translation_source == source and result.recall_sources == ["BM25"]
        assert [hit.excerpt for hit in result.hits] == [FEVER]
    assert calls == ["发烧", "发热"]
    assert not await retrieve_evidence(corpus, query="发烧", settings=test_settings)
    for q, body in (("糖尿病足", FOOT), ("创面愈合", FOOT), ("纳米酶", "Nanozyme activity.")):
        result = await retrieve_evidence_detailed(corpus, query=q, settings=test_settings)
        assert result.cross_lingual and result.translation_source == "dictionary"
        assert body in {hit.excerpt for hit in result.hits}
        assert not any(hit.excerpt == OTHER for hit in result.hits)
    mixed = await translate_retrieval_query(
        "糖尿病足 AND (纳米酶 OR MRSA) 4% LACS", ai, transport=httpx.MockTransport(respond)
    )
    assert mixed.translation_source == "dictionary" and "4% LACS" in mixed.english_query
    assert not re.search(r'\b(AND|OR|NOT)\b|[][()",]', mixed.english_query)
    assert calls == ["发烧", "发热"]


@pytest.mark.parametrize(
    "value",
    [
        "",
        "fever[Mesh]",
        "fever OR pain",
        "(fever)",
        '"fever"',
        "fever\n",
        "MRN: 123",
        "x" * 301,
        "timeout",
        500,
    ],
)
async def test_failure(corpus, ai, value):
    calls = []

    def respond(req):
        calls.append(req)
        if value == "timeout":
            raise httpx.ReadTimeout("offline")
        return httpx.Response(500) if value == 500 else completion(value)

    with patch("app.services.rag.pubmed_query.asyncio.sleep", new_callable=AsyncMock):
        for _ in range(2):
            result = await retrieve_evidence_detailed(
                corpus, settings=ai, query="发烧压疮", transport=httpx.MockTransport(respond)
            )
            assert result.translation_source == "fallback" and "Pressure" in result.translated_query
            assert any("压疮" in h.excerpt for h in result.hits)
    assert len(calls) == (4 if value in ("timeout", 500) else 2)


async def test_private(corpus, ai):
    s = ai.model_copy(update=dict(embedding_api_key="mock", rerank_api_key="mock"))
    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(400)

    for q in ("患者 张三 住院号123456 发烧", "patient_id=123 fever"):
        result = await retrieve_evidence_detailed(
            corpus, query=q, settings=s, transport=httpx.MockTransport(respond)
        )
        assert result.recall_sources == ["BM25"]
    assert not calls


async def test_hybrid(db_manager, ai, tmp_path):
    s = ai.model_copy(
        update=dict(
            embedding_api_key="mock",
            embedding_base_url="https://mock.invalid/v1",
            embedding_dimension=2,
            rerank_api_key="mock",
            rerank_base_url="https://mock.invalid/rerank",
            qdrant_url=None,
            qdrant_local_path=tmp_path,
        )
    )
    batches = []
    reranks = []

    def respond(req):
        body = json.loads(req.content)
        if req.url.path.endswith("completions"):
            return completion("febrile")
        data = body["input"]
        if req.url.path.endswith("rerank"):
            reranks.append(data)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": i, "relevance_score": 0.95 if t == FEVER else 0.01}
                        for i, t in enumerate(data["documents"])
                    ]
                },
            )
        batches.append(data)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "index": i,
                        "embedding": [
                            1.0,
                            0.1
                            if t == OTHER
                            else 0.2
                            if "糖尿病足" in t or "Diabetic" in t
                            else 0.0,
                        ],
                    }
                    for i, t in enumerate(data)
                ]
            },
        )

    transport = httpx.MockTransport(respond)
    async with db_manager.sessionmaker() as db:
        for t in (FEVER, OTHER, "糖尿病足 " + FOOT):
            await put(db, s, t, transport)
        batches.clear()
        result = await retrieve_evidence_detailed(db, query="发烧", settings=s, transport=transport)
        assert batches == [["发烧", "febrile"]]
        assert result.mode == "hybrid_rrf_rerank" and result.recall_sources == [
            "BM25",
            "Dense",
            "Rerank",
        ]
        assert len(reranks) == 1 and reranks[0]["query"] == "发烧 (febrile)"
        assert len(set(reranks[0]["documents"])) == 3
        assert [h.excerpt for h in result.hits] == [FEVER]
        plain = s.model_copy(update={"rerank_api_key": None})
        dense = await retrieve_evidence(db, query="发烧", settings=plain, transport=transport)
        assert dense[0].relevance_score == 0.5
        both = await retrieve_evidence(db, query="糖尿病足", settings=plain, transport=transport)
        assert len({h.chunk_id for h in both}) == len(both) == 3
        assert both[0].excerpt.endswith(FOOT)
        assert both[0].relevance_score == 0.99
        assert both[1].relevance_score == round((1 / 62) / (2 / 61), 4)
        # Even a fully refused result must report the attempted channels and final mode.
        strict = s.model_copy(update={"rerank_refusal_threshold": 0.99})
        refused = await retrieve_evidence_detailed(
            db, query="发烧", settings=strict, transport=transport
        )
        assert not refused.hits and refused.mode == "hybrid_rrf_rerank"
        assert refused.recall_sources == ["BM25", "Dense", "Rerank"]


async def test_route(corpus, db_manager, test_settings):
    app = create_app(test_settings, db_manager)
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        1, "dr", "医生", UserRole.DOCTOR, None
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for q in ("糖尿病足", "水凝胶"):
            r = await c.post("/api/v1/rag/search", json={"query": q})
            assert r.status_code == 200
            data = r.json()
            assert (
                data["original_query"] == q and data["translated_query"] and data["cross_lingual"]
            )
            assert data["mode"] == "bm25_offline" and data["translation_source"] == "dictionary"
            assert data["recall_sources"] == ["BM25"] and bool(data["hits"]) == (q == "糖尿病足")


async def test_pipeline(db_manager, test_settings, gt):
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as db:
        wound = await db.scalar(select(Wound))
        doc = await put(
            db,
            test_settings,
            FOOT,
            source_origin="PUBMED_API",
            pmid="12345678",
            doi_or_ref="10.1234/abc",
            content_scope="ABSTRACT_ONLY",
        )
        await put(db, test_settings, FEVER)
        _, _, hits = await _gather_three_way_evidence(
            db_manager,
            wound=wound,
            intent=IntentPlan(rag_keywords=["糖尿病足", "清创"]),
            settings=test_settings,
        )
        ev = next(x for x in hits if x.doc_id == doc.doc_id)
        assert (ev.excerpt, ev.pmid, ev.doi_normalized, ev.content_scope) == (
            FOOT,
            "12345678",
            "10.1234/abc",
            "ABSTRACT_ONLY",
        )
        fever = (await retrieve_evidence(db, query="fever", settings=test_settings))[0]
        for text, item, ok in [
            ("糖尿病足需评估清创需求。", ev, True),
            ("需评估发热情况。", fever, True),
            ("需评估生物膜。", fever, False),
        ]:
            gt.evidences = [item]
            assert bool(_select_aligned_citation_ids(text, [item])) == ok
            claim = DraftClaim(
                statement=text, claim_type="CARE_ADVICE", citation_ids=[item.citation_id]
            )
            result = verify_clinical_draft(
                StructuredClinicalDraft(claims=[claim], summary_md=text), gt
            )
            assert result.layers[2].passed == ok
            assert (result.status == "failed") != ok
