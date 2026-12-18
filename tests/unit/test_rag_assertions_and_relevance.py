"""Unit tests for P1-18 (medical sentence splitting & assertion heal) & P1-19 (BM25 relevance)."""

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.main import create_app, lifespan
from app.models import KnowledgeChunk
from app.services.rag.bm25_index import get_bm25_index, tokenize_medical_text
from app.services.rag.ingestion import (
    _extract_assertions,
    rebuild_knowledge_assertions,
    split_medical_sentences,
)
from app.services.rag.retriever import retrieve_evidence
from app.services.rag.vector_store import LocalQdrantVectorStore
from app.services.seed_service import seed_demo_data_if_empty

# ---------------------------------------------------------------------------
# P1-18: Medical sentence splitting, list prefix cleaning & assertion rebuild
# ---------------------------------------------------------------------------


def test_p1_18_medical_sentence_splitting_protects_numbers_ranges_and_abbrevs() -> None:
    """Decimals, percentages, ranges, units, and academic abbreviations stay intact."""
    text = (
        "- 4% LACS 水凝胶在 pH 6.5–7.0 生理微环境下 24 小时缓释 25%–28%。\n"
        "1. 当出现 pH 7.5–8.5、高糖 22.2 mmol/L 及局部温度 >37.8 °C 时，24 小时释药最高达 86.3%。\n"
        "2) 72h / 1min = 4320 倍稳定性与 63.9% ROS 清除率（见 P.1 与 Fig. 2，Dr. Lin et al. "
        "vs. control, e.g. v1.0, No. 3）。\n"
        "4% LACS 凝胶网络发生响应性解离。86.3% 爆发释药用于感染高峰。\n"
        "See Fig. 2 and P.1 for details (i.e. pH 7.5–8.5). Next English sentence! Is it stable?\n"
    )

    sentences = split_medical_sentences(text)
    assert any("4% LACS" in s and "pH 6.5–7.0" in s and "25%–28%" in s for s in sentences)
    assert any(
        "pH 7.5–8.5" in s and "22.2 mmol/L" in s and ">37.8 °C" in s and "86.3%" in s
        for s in sentences
    )
    assert any(
        "72h / 1min = 4320 倍" in s
        and "63.9%" in s
        and "P.1" in s
        and "Fig. 2" in s
        and "Dr. Lin et al." in s
        and "v1.0" in s
        for s in sentences
    )
    assert any(s == "See Fig. 2 and P.1 for details (i.e. pH 7.5–8.5)." for s in sentences)
    assert any(s == "Next English sentence!" for s in sentences)
    assert any(s == "Is it stable?" for s in sentences)

    # Verify list prefixes ("- ", "1. ", "2) ") are stripped while leading figures survive intact
    assertions = _extract_assertions(text)
    assert len(assertions) == 5
    assert assertions[0].startswith("4% LACS 水凝胶在 pH 6.5–7.0")
    assert assertions[1].startswith("当出现 pH 7.5–8.5")
    assert "22.2 mmol/L" in assertions[1]
    assert ">37.8 °C" in assertions[1]
    assert "86.3%" in assertions[1]
    assert assertions[2].startswith("72h / 1min = 4320 倍")
    assert "63.9%" in assertions[2]
    assert assertions[3].startswith("4% LACS 凝胶网络")
    assert assertions[4].startswith("86.3% 爆发释药")

    # Also verify standalone leading figures without list punctuation are never eaten
    leading_nums = _extract_assertions(
        "24 小时累计释药率达 86.3%。\n22.2 mmol/L 属于高糖应激水平。\n72h 持续催化活性保持稳定。"
    )
    assert leading_nums[0].startswith("24 小时")
    assert leading_nums[1].startswith("22.2 mmol/L")
    assert leading_nums[2].startswith("72h 持续")


async def test_p1_18_seeded_docs_preserve_key_numbers_and_rebuild_heals_legacy_chunks(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Seeded medical corpora retain intact assertions and legacy corrupted chunks self-heal."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        chunks = list(
            (await session.scalars(select(KnowledgeChunk).order_by(KnowledgeChunk.id.asc()))).all()
        )
        assert len(chunks) >= 8
        all_assertions_text = "\n".join(
            a for c in chunks for a in json.loads(c.supported_assertions_json)
        )
        for token in (
            "4320 倍",
            "63.9%",
            "4% 接枝率",
            "pH 6.5–7.0",
            "pH 7.5–8.5",
            "22.2 mmol/L",
            "86.3%",
            "37.8 °C",
            "55%–75%",
            "3.0–8.5 mS/cm",
        ):
            assert token in all_assertions_text, f"Missing expected assertion token: {token}"

        # Simulate legacy broken assertions saved before P1-18 fix (split decimals & eaten digits)
        target_child = next(c for c in chunks if c.chunk_role == "CHILD" and "86.3%" in c.content)
        target_child.supported_assertions_json = json.dumps(
            ["% 接枝率硫辛酸-壳聚糖", "3%（约为生理缓释态的 3 倍）"], ensure_ascii=False
        )
        await session.commit()
        await get_bm25_index().sync_from_db(session, force=True)

        # First rebuild heals the corrupted chunk & refreshes BM25 in-memory assertions
        updated_first = await rebuild_knowledge_assertions(session)
        assert updated_first == 1

        repaired_item = get_bm25_index().get_item_by_chunk_id(target_child.id)
        assert repaired_item is not None
        joined_repaired = " ".join(repaired_item.supported_assertions)
        assert "86.3%" in joined_repaired
        assert not any(a.startswith("% ") for a in repaired_item.supported_assertions)

        # Second rebuild is strictly idempotent (0 rows changed)
        updated_second = await rebuild_knowledge_assertions(session)
        assert updated_second == 0

        # Corrupt again and verify FastAPI lifespan heals automatically even with auto_seed=False
        target_child.supported_assertions_json = json.dumps(["broken legacy"], ensure_ascii=False)
        await session.commit()

    no_seed_settings = test_settings.model_copy(update={"auto_seed_demo_data": False})
    app = create_app(settings=no_seed_settings, db=db_manager)
    async with lifespan(app), db_manager.sessionmaker() as verify_s:
        healed = await verify_s.get(KnowledgeChunk, target_child.id)
        assert healed is not None
        assert "86.3%" in healed.supported_assertions_json


# ---------------------------------------------------------------------------
# P1-19: BM25 relevance gate, zero-hit empty return & absolute scoring
# ---------------------------------------------------------------------------


async def test_p1_19_irrelevant_empty_and_punctuation_queries_return_empty_evidence(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Unrelated, empty, or punctuation-only queries return [] even with matching wound_type."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    assert tokenize_medical_text("") == []
    assert tokenize_medical_text("   \t\n  ") == []
    assert tokenize_medical_text("！？。，、；：...---___") == []

    async with db_manager.sessionmaker() as session:
        for bad_query in (
            "",
            "   ",
            "！？。...---",
            "量子卫星火星轨道计算",
            "足球世界杯赛程",
        ):
            hits_no_tag = await retrieve_evidence(
                session,
                query=bad_query,
                wound_type=None,
                top_k=5,
                settings=test_settings,
            )
            hits_with_tag = await retrieve_evidence(
                session,
                query=bad_query,
                wound_type="DIABETIC_FOOT",
                top_k=5,
                settings=test_settings,
            )
            assert hits_no_tag == [], f"Expected empty for {bad_query!r}, got {hits_no_tag}"
            assert hits_with_tag == [], (
                f"Expected empty with wound_type for {bad_query!r}, got {hits_with_tag}"
            )


async def test_p1_19_medical_queries_recall_accurately_with_calibrated_absolute_scores(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    """Medical queries recall expected documents and differentiate weak vs strong matches."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        cases = (
            ("糖尿病足感染 pH ROS", "DIABETIC_FOOT", "糖尿病足"),
            ("4% LACS 三响应 86.3%", "DIABETIC_FOOT", "LACS"),
            ("ZFMs POD SOD 4320", "DRUG_RESISTANT", "ZFMs"),
            ("术后切口 SSI 渗出液", "POST_OP_SSI", "SSI"),
            ("压疮换药 湿润度", "PRESSURE_ULCER", "压疮"),
        )
        for query, wtype, expected_substr in cases:
            evidences = await retrieve_evidence(
                session,
                query=query,
                wound_type=wtype,
                top_k=3,
                settings=test_settings,
            )
            assert len(evidences) >= 1, f"Query failed to recall: {query}"
            assert evidences[0].retrieval_mode == "bm25_offline"
            assert expected_substr in evidences[0].title or expected_substr in evidences[0].excerpt
            assert 0.0 < evidences[0].relevance_score <= 0.99

        # Compare single-term weaker query vs rich multi-term query: no weak-hit 0.99 inflation!
        weak_hits = await retrieve_evidence(
            session,
            query="营养支持",
            wound_type=None,
            top_k=3,
            settings=test_settings,
        )
        strong_hits = await retrieve_evidence(
            session,
            query="ZFMs 纳米酶 POD SOD MRSA 4320倍 63.9% 抗菌",
            wound_type="DRUG_RESISTANT",
            top_k=3,
            settings=test_settings,
        )
        assert len(weak_hits) >= 1
        assert len(strong_hits) >= 1
        assert weak_hits[0].relevance_score < 0.7
        assert strong_hits[0].relevance_score > weak_hits[0].relevance_score


async def test_p1_19_hybrid_dense_fallback_when_bm25_empty_and_rerank_filtering(
    test_settings: Settings,
    db_manager: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hybrid mode keeps dense_hits even when BM25 returns [] and preserves RRF + Rerank."""
    await seed_demo_data_if_empty(db_manager, test_settings)

    async with db_manager.sessionmaker() as session:
        child_chunks = list(
            (
                await session.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.chunk_role == "CHILD")
                    .order_by(KnowledgeChunk.id.asc())
                )
            ).all()
        )
        assert len(child_chunks) >= 2
        target_chunk_id = child_chunks[0].id
        second_chunk_id = child_chunks[1].id

        async def _mock_dense_search(
            self: LocalQdrantVectorStore,
            query: str,
            *,
            top_k: int = 10,
            transport: httpx.AsyncBaseTransport | None = None,
        ) -> list[tuple[int, float]]:
            return [(target_chunk_id, 0.88), (second_chunk_id, 0.62)]

        monkeypatch.setattr(LocalQdrantVectorStore, "search", _mock_dense_search)

        # 1. Hybrid RRF without rerank: BM25 returns [] for unseen vocabulary, Dense still recalls!
        hybrid_no_rerank = test_settings.model_copy(
            update={
                "embedding_api_key": "mock-embed-key",
                "embedding_base_url": "https://mock-embed.local/v1",
                "rerank_api_key": None,
            }
        )
        ev_rrf = await retrieve_evidence(
            session,
            query="semantic paraphrased nanocatalytic dressing",
            wound_type=None,
            top_k=3,
            settings=hybrid_no_rerank,
        )
        assert len(ev_rrf) == 2
        assert ev_rrf[0].retrieval_mode == "hybrid_rrf"
        assert ev_rrf[0].chunk_id == target_chunk_id
        # Single-channel dense-only rank-1 RRF is half of dual-channel max (NOT inflated to 0.99)
        assert 0.45 <= ev_rrf[0].relevance_score <= 0.55

        # 2. Hybrid RRF + Rerank: retains high-confidence hit and filters low-confidence (< 0.1)
        hybrid_with_rerank = hybrid_no_rerank.model_copy(
            update={
                "rerank_api_key": "mock-rerank-key",
                "rerank_base_url": "https://mock-rerank.local/rerank",
                "rerank_refusal_threshold": 0.05,  # enforce MIN_RERANK_CONFIDENCE = 0.1 floor
            }
        )

        def _mock_rerank_transport(request: httpx.Request) -> httpx.Response:
            body: dict[str, Any] = {
                "output": {
                    "results": [
                        {"index": 0, "relevance_score": 0.86},
                        {"index": 1, "relevance_score": 0.07},
                    ]
                }
            }
            return httpx.Response(200, json=body)

        ev_rerank = await retrieve_evidence(
            session,
            query="semantic paraphrased nanocatalytic dressing",
            wound_type=None,
            top_k=3,
            settings=hybrid_with_rerank,
            transport=httpx.MockTransport(_mock_rerank_transport),
        )
        assert len(ev_rerank) == 1
        assert ev_rerank[0].retrieval_mode == "hybrid_rrf_rerank"
        assert ev_rerank[0].chunk_id == target_chunk_id
        assert ev_rerank[0].relevance_score == 0.86
