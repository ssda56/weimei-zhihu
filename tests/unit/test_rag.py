"""Unit tests for the independent medical RAG module (sha256 dedup, offline BM25 & Hybrid RRF)."""

import httpx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app
from app.services.rag import DocumentMetadata, ingest_document, retrieve_evidence
from app.services.seed_service import seed_demo_data_if_empty


async def _login_doctor(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "dr.lin", "password": "WeimeiDoctor#2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_rag_sha256_dedup_and_offline_bm25_search(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    await seed_demo_data_if_empty(db_manager, test_settings)
    app = create_app(settings=test_settings, db=db_manager)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        doc_headers = await _login_doctor(client)

        # 1. Seeded 5 authoritative documents are visible
        docs_resp = await client.get("/api/v1/rag/documents", headers=doc_headers)
        assert docs_resp.status_code == 200
        docs = docs_resp.json()
        assert len(docs) == 5

        # 2. Upload new markdown document -> Parent-Child indexed
        md_bytes = (
            "# 糖尿病足清创与生物膜管理\n"
            "慢性糖尿病足创面常存在细菌生物膜屏障，规范锐性清创配合 pH/ROS 动态监测"
            "可显著改善微环境评估精度。\n"
        ).encode()
        up1 = await client.post(
            "/api/v1/rag/documents",
            headers=doc_headers,
            files={"file": ("dfu_biofilm.md", md_bytes, "text/markdown")},
            data={
                "title": "糖尿病足生物膜清创规范",
                "source_type": "GUIDELINE",
                "evidence_level": "LEVEL_1A",
                "wound_tags": "DIABETIC_FOOT,生物膜",
                "year": "2026",
            },
        )
        assert up1.status_code == 201, up1.text
        res1 = up1.json()
        assert res1["deduplicated"] is False
        assert res1["parent_chunks"] >= 1
        assert res1["child_chunks"] >= 1

        # 3. Re-upload identical content -> sha256 deduplicated!
        up2 = await client.post(
            "/api/v1/rag/documents",
            headers=doc_headers,
            files={"file": ("dfu_biofilm_copy.md", md_bytes, "text/markdown")},
            data={"title": "重复上传测试"},
        )
        assert up2.status_code == 201
        res2 = up2.json()
        assert res2["deduplicated"] is True
        assert res2["doc_id"] == res1["doc_id"]

        # 4. Offline BM25 search finds ZFMs 4320x stability & 4% LACS 86.3% release
        search_resp = await client.post(
            "/api/v1/rag/search",
            headers=doc_headers,
            json={"query": "ZFMs 纳米酶 72h 4320倍 POD 抗菌", "wound_type": "DRUG_RESISTANT"},
        )
        assert search_resp.status_code == 200
        search_body = search_resp.json()
        assert search_body["mode"] == "bm25_offline"
        assert len(search_body["hits"]) >= 1
        top_hit = search_body["hits"][0]
        assert "4320" in top_hit["parent_context"] or "4320" in top_hit["excerpt"]
        assert len(top_hit["supported_assertions"]) >= 1


async def test_rag_hybrid_degrades_gracefully_when_embedding_api_fails(
    db_manager: DatabaseManager,
) -> None:
    hybrid_settings = Settings(
        app_env="test",
        db_backend="sqlite",
        jwt_secret_key="test-secret-key-with-sufficient-length-32-chars",
        embedding_api_key="mock-key",
        embedding_base_url="https://mock-embed.local/v1",
        rerank_api_key="mock-rerank-key",
        rerank_base_url="https://mock-rerank.local/rerank",
    )

    def _failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=503, json={"error": "upstream unavailable"})

    failing_transport = httpx.MockTransport(_failing_handler)

    async with db_manager.sessionmaker() as session:
        await ingest_document(
            session,
            filename="lacs_test.md",
            content_bytes=(
                "# 4% LACS 三响应释药\n"
                "在 pH 升高、ROS 升高与高糖应激下 4% LACS 累计释药率最高可达 86.3%。"
            ).encode(),
            metadata=DocumentMetadata(
                title="4% LACS 实验数据",
                source_type="PROJECT_EXP",
                evidence_level="PRECLINICAL",
                wound_tags=["DIABETIC_FOOT", "LACS"],
            ),
            settings=hybrid_settings,
            transport=failing_transport,
        )

        # Even with 503 upstream failure, retrieve_evidence must degrade cleanly to BM25-Only!
        evidences = await retrieve_evidence(
            session,
            query="LACS 三响应 86.3%",
            wound_type="DIABETIC_FOOT",
            top_k=3,
            settings=hybrid_settings,
            transport=failing_transport,
        )
        assert len(evidences) >= 1
        assert evidences[0].retrieval_mode == "bm25_offline"
        assert "86.3%" in evidences[0].excerpt
