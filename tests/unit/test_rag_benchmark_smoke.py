"""Tiny end-to-end runs only. The full ladder is an explicit offline CLI operation."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.rag.ingestion import _split_into_parent_child
from scripts import benchmark_rag_capacity as capacity


def test_full_length_unique_papers_and_projection() -> None:
    hashes = set()
    for i in range(5):
        _, body = capacity.paper(i)
        assert 14000 <= len(body) <= 20000
        hashes.add(hashlib.sha256(body.encode()).digest())
        assert 50 <= sum(len(block[3]) for block in _split_into_parent_child(body)) <= 80
    assert len(hashes) == 5
    vector = capacity.MockAPI(1024).vector("ZFMs 86.3%")
    assert len(vector) == 1024 and sum(x * x for x in vector) == pytest.approx(1)
    assert len(capacity.queries(1000)) == 25
    assert capacity.stats([1, 2, 3, 4, 5])["p95"] == 5


async def test_tiny_disk_ladder(tmp_path: Path) -> None:
    opts = capacity.parse(
        [
            "--stages",
            "1",
            "--embedding-dim",
            "64",
            "--queries",
            "6",
            "--concurrency",
            "2",
            "--report-md",
            str(tmp_path / "smoke.md"),
        ]
    )
    rows = []
    for mode in opts.modes:
        with capacity.workspace() as root:
            events = []
            await capacity.run_mode(
                opts, mode, root, lambda row, events=events: events.append(deepcopy(row))
            )
            row = events[-1]
            assert row["phase"] == "finished" and "stop" not in row
            assert row["docs"] == row["unique_sha"] == 1 and row["duplicates"] == 0
            assert 50 <= row["children"] <= 80 and row["restart_docs"] == 0
            assert row["peak"] >= row["rss"] > 0
            assert row["disk"]["fts"] > 0 and row["disk"]["db"] > 0
            assert row["quality"]["recall"] == 1 and row["quality"]["false_rate"] == 0
            assert row["quality"]["negative"] == 5
            assert row["offline"]["path"] == "bm25_offline"
            for kind in ("single", "concurrent"):
                run = row[kind]
                assert run["success_pct"] == 100
                for sample in run["samples"]:
                    assert sample["wall_ms"] == pytest.approx(
                        sample["mock_external_api_ms"] + sample["local_ms"], abs=0.001
                    )
                assert (run["mock"]["mean"] > 0) == (mode == "hybrid")
            if mode == "hybrid":
                assert row["points"] == row["children"] == row["reopened_points"]
                assert row["disk"]["qdrant"] > 0
            rows.append(row)
        assert not root.exists()
    report = dict(
        environment=capacity.environment(),
        parameters={k: v for k, v in vars(opts).items() if not k.startswith("report")},
        rows=rows,
    )
    capacity.save(opts, report)
    assert len(json.loads(opts.report_json.read_text(encoding="utf8"))["rows"]) == 2
    assert "BM25" in opts.report_md.read_text(encoding="utf8")


async def test_guard_does_not_advance(tmp_path: Path) -> None:
    options = capacity.parse(["--stages", "1,2", "--max-rss-mb", "1"])
    rows = []
    await capacity.run_mode(options, "bm25", tmp_path, lambda row: rows.append(deepcopy(row)))
    assert {r["target"] for r in rows} == {1}
    assert "RSS" in rows[-1]["stop"] and rows[-1]["docs"] == 0
