"""Offline incremental capacity benchmark. No external credentials or services required."""

import argparse
import asyncio
import ctypes
import gc
import hashlib
import json
import math
import multiprocessing
import os
import platform
import random
import re
import sqlite3
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import mean, median
from time import perf_counter as clock
from unittest.mock import patch

import httpx
import numpy as np
import structlog
from sqlalchemy import func, select

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.models import Base, KnowledgeChunk, KnowledgeDoc
from app.services.rag import DocumentMetadata, ingest_document, retrieve_evidence
from app.services.rag.bm25_index import MedicalBM25Index, close_bm25_index
from app.services.rag.vector_store import close_vector_stores, get_vector_store
from app.services.rag.workers import run_blocking, start_workers, stop_workers

MIB = 1024**2
SEED = 90106
WOUNDS = [
    ("DIABETIC_FOOT", "糖尿病足"),
    ("POST_OP_SSI", "术后切口"),
    ("PRESSURE_ULCER", "压疮"),
    ("DRUG_RESISTANT", "耐药菌感染"),
]
# Each pair is a study topic and a manually authored retrieval question, not an id token.
TARGETS = [
    ("足底减压鞋垫与跖骨头压力分布", "糖尿病足 跖骨头 减压鞋垫"),
    ("缝线张力与切口裂开风险", "术后切口 缝线张力 裂开"),
    ("骶尾部翻身间隔与剪切力", "压疮 骶尾部 翻身 剪切力"),
    ("MRSA biofilm confocal microscopy", "MRSA biofilm confocal imaging"),
    ("高糖 22.2 mmol/L 与成纤维细胞迁移", "糖尿病足 22.2 mmol/L 成纤维细胞迁移"),
    ("4% LACS 接枝凝胶的爆发释药", "4% LACS 术后 爆发释药"),
    ("MXene 柔性阵列与坐骨压力漂移", "MXene 坐骨 压力漂移"),
    ("ZFMs POD SOD 级联催化与 ROS 清除", "ZFMs POD SOD ROS cascade"),
    ("趾肱指数和微循环灌注", "糖尿病足 趾肱指数 灌注"),
    ("incisional drainage and SSI surveillance", "SSI postoperative drainage surveillance"),
    ("foam dressing moisture retention", "pressure ulcer foam dressing retention"),
    ("抗菌率 86.3% 的铜绿假单胞菌模型", "86.3% 铜绿假单胞菌 抗菌率"),
    ("神经病变与单丝触觉阈值", "糖尿病足 单丝触觉 神经病变"),
    ("72h 持续作用与 4320倍 时间尺度", "4320倍 72h 持续作用"),
    ("肌肉深层损伤和红外热成像", "压疮 深层损伤 红外热成像"),
    ("ESBL susceptibility and polymicrobial cultures", "ESBL resistance polymicrobial culture"),
    ("足背动脉多普勒波形", "糖尿病足 多普勒 足背动脉"),
    ("MXene 电极阻抗与 pH 交叉敏感性", "MXene pH 电极阻抗 交叉敏感"),
    ("heel offloading and capillary refill", "heel pressure relief capillary refill"),
    ("纳米酶介导的耐药菌胞外基质降解", "纳米酶 胞外基质 降解"),
]
NEGATIVES = [
    "火星轨道卫星天线",
    "世界杯足球赛程",
    "交响乐团小提琴协奏曲",
    "medieval castle heraldry",
    "quantum astrophysics quasars",
]
SECTIONS = ["Abstract", "Methods", "Results", "Discussion", "Clinical Recommendations"]
MATERIALS = [
    "ZFMs 纳米酶",
    "4% LACS 水凝胶",
    "MXene 电极",
    "聚氨酯敷料",
    "微孔硅胶",
    "复合纤维膜",
    "亲水薄膜",
]
FEATURES = [
    "渗出液电导率",
    "湿润度",
    "氧化应激",
    "创缘温差",
    "肉芽组织比例",
    "pH 梯度",
    "ROS 时序变化",
    "局部血糖",
]
METHODS = ["双盲复核", "分层抽样", "交叉验证", "配对分析", "独立标注", "重复测量", "留一法验证"]
SITES = ["中央区", "创面边界", "近心端", "远心端", "侧缘", "基底区域"]


def paper(i: int) -> tuple[DocumentMetadata, str]:
    rng = random.Random(SEED + i)
    tag, wound = WOUNDS[i % 4]
    year = rng.randint(2016, 2025)
    doi = f"10.0000/synthetic.{year}.{i + 1:05}"
    authors = f"{rng.choice(['Chen', 'Lin', 'Liu', 'Zhao', 'Wu'])} {rng.choice('ABCDE')}. et al."
    material = rng.choice(MATERIALS)
    focus, control = rng.sample(FEATURES, 2)
    topic = (
        TARGETS[i][0]
        if i < len(TARGETS)
        else (
            f"{material}下{focus}与{control}的{rng.choice(METHODS)}，{rng.randint(34, 410)}例队列"
        )
    )
    title = f"{wound} · {topic}（{year}，中心{i + 1:04}）"
    paragraphs = []
    for n, section in enumerate(SECTIONS):
        paragraphs.append(f"## {section}")
        intro = [
            f"{authors} {year}. DOI {doi}. {title}。本研究使用模拟数据评估{focus}。",
            f"采用{rng.choice(METHODS)}记录{wound}病例的{control}，观察组材料为{material}。",
            f"以{focus}为主要观察终点，报告各时点的分布及差异。",
            f"对照{control}与{focus}的动态轨迹，考虑潜在的基线差异。",
            "以下仅供模拟研究复核。缺测时需核查采集记录，组间差异不推断为干预效果。",
        ][n]
        paragraphs.append(intro)
        length = len(intro)
        while length < rng.randint(2750, 2950):
            site = rng.choice(SITES)
            method = rng.choice(METHODS)
            other = rng.choice(FEATURES)
            group = rng.choice(["validation", "derivation", "external", "paired", "longitudinal"])
            size = rng.randint(24, 240)
            day = rng.randint(1, 56)
            delta = rng.uniform(-12, 24)
            phase = [
                f"研究问题涉及{wound}的{focus}变化是否与{other}一致，比较{material}与常规记录。",
                f"在{site}完成{rng.randint(2, 8)}次技术复测，"
                f"采用{method}评价随访第{day}天的{focus}。",
                f"{site}记录的{other}相对变化为{delta:.2f}%，"
                f"组内相关系数为{rng.uniform(0.3, 0.95):.3f}。",
                f"考虑{other}与材料吸附的混杂效应，{method}显示{site}的观察差异存在不确定性。",
                f"复核{site}的{focus}时，建议比对{other}及{rng.randint(1, 7)}天内的仪器质控记录。",
            ][n]
            pieces = [
                f"在{size}例{group}亚组中，年龄中位数{rng.randint(40, 85)}岁，"
                f"基线面积{rng.uniform(1, 24):.2f} cm²，观察期{day}天。"
                f"{site}的温度为{rng.uniform(33, 39):.2f} °C，pH {rng.uniform(5, 9):.2f}，"
                f"湿润度{rng.uniform(32, 85):.1f}%，局部血糖{rng.uniform(2, 19):.1f} mmol/L。",
                f"The {group} cohort included {size} simulated observations. "
                f"At day {day}, the adjusted contrast was {delta:.2f}% "
                f"(95% CI {delta - rng.uniform(1, 8):.2f} to {delta + rng.uniform(1, 8):.2f}). "
                f"Missing records accounted for {rng.uniform(0, 12):.2f}% of visits.",
                f"通过{method}核对{material}相关信号。ROS 浓度{rng.uniform(5, 250):.2f} μmol/L，"
                f"电导率{rng.uniform(1, 18):.3f} mS/cm。排除{rng.randint(0, 8)}份采集异常记录后，"
                f"{focus}与{control}的秩相关系数为{rng.uniform(-0.9, 0.9):.3f}。",
                rng.choice(
                    [
                        "Readers were masked to visit order during image scoring.",
                        "Repeated samples were grouped by participant "
                        "to avoid information leakage.",
                        "Instrument drift was estimated using paired reference measurements.",
                        "Sensitivity analyses retained visits with incomplete secondary outcomes.",
                        "This observational comparison cannot establish a causal effect.",
                    ]
                ),
            ]
            rng.shuffle(pieces)
            paragraph = phase + " " + " ".join(pieces)
            paragraphs.append(paragraph)
            length += len(paragraph) + 1
    return DocumentMetadata(
        title=title, source_type="SCI_PAPER", year=year, doi_or_ref=doi, wound_tags=[tag]
    ), "\n".join(paragraphs)


def queries(count: int) -> list[tuple[str, str | None, int | None]]:
    items = [(q, WOUNDS[i % 4][0], i + 1) for i, (_, q) in enumerate(TARGETS[:count])]
    items.extend((q, None, None) for q in NEGATIVES)
    random.Random(SEED).shuffle(items)
    return items


WORDS = re.compile(r"[a-z]+[0-9]*|\d+(?:\.\d+)?%?|[\u4e00-\u9fff]+")
ALIASES = {
    "imaging": "microscopy",
    "postoperative": "incisional",
    "relief": "offloading",
    "cultures": "culture",
    "cascade": "级联",
    "ulcer": "压疮",
    "resistance": "耐药菌",
}


def tokens(text):
    result = set()
    for word in WORDS.findall(text.lower()):
        word = ALIASES.get(word, word)
        if "\u4e00" <= word[0] <= "\u9fff":
            result.update(word[i : i + 2] for i in range(len(word) - 1))
        elif len(word) > 1 and word not in {
            "the",
            "and",
            "for",
            "with",
            "from",
            "of",
            "to",
            "at",
            "in",
        }:
            result.add(word)
    return result


class MockAPI:
    def __init__(self, dim):
        self.basis = np.random.default_rng(SEED).standard_normal((2048, dim), dtype=np.float32)
        self.vectors = 0

    def vector(self, text):
        keys = sorted(zlib.crc32(t.encode(), SEED) % len(self.basis) for t in tokens(text))
        value = self.basis[keys or [0]].sum(axis=0)
        return (value / np.linalg.norm(value)).tolist()

    def transport(self, timing):
        def respond(req):
            start = clock()
            try:
                body = json.loads(req.content)["input"]
                if req.url.path == "/embeddings":
                    self.vectors += len(body)
                    data = [
                        {"embedding": self.vector(text), "index": i} for i, text in enumerate(body)
                    ]
                    return httpx.Response(200, json={"data": data})
                if req.url.path != "/rerank":
                    raise ValueError("Unexpected offline route")
                query = tokens(body["query"])
                results = [
                    {"index": i, "relevance_score": len(query & tokens(doc)) / max(1, len(query))}
                    for i, doc in enumerate(body["documents"])
                ]
                return httpx.Response(200, json={"results": results})
            finally:
                timing.append((clock() - start) * 1000)

        return httpx.MockTransport(respond)


def memory():
    if os.name == "nt":

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("faults", ctypes.c_uint32),
                ("peak", ctypes.c_size_t),
                ("rss", ctypes.c_size_t),
                ("rest", ctypes.c_size_t * 6),
            ]

        info = Counters()
        info.cb = ctypes.sizeof(info)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.c_void_p(-1), ctypes.byref(info), info.cb
        ):
            raise ctypes.WinError()
        return info.rss / MIB, info.peak / MIB
    status = Path("/proc/self/status").read_text()
    return tuple(
        int(re.search(rf"^{key}:\s+(\d+)", status, re.M)[1]) / 1024 for key in ("VmRSS", "VmHWM")
    )


def environment():
    if os.name == "nt":
        data = (ctypes.c_uint64 * 8)()
        data[0] = ctypes.sizeof(data)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)):
            raise ctypes.WinError()
        ram = data[1]
    else:
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return dict(
        os=platform.platform(),
        cores=os.cpu_count(),
        ram_mb=round(ram / MIB),
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        qdrant=version("qdrant-client"),
        numpy=np.__version__,
        seed=SEED,
        utc=datetime.now(UTC).isoformat(),
    )


def stats(values):
    if not values:
        return None
    return {
        k: round(v, 3)
        for k, v in dict(
            mean=mean(values),
            median=median(values),
            p95=sorted(values)[math.ceil(len(values) * 0.95) - 1],
            max=max(values),
        ).items()
    }


class Guard:
    def __init__(self, options):
        self.options = options
        self.start = clock()
        self.cpu = time.process_time()
        self.peak = 0
        self.stop = threading.Event()
        self.reason = ""
        self.initial_peak = memory()[1]
        self.signal = None
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def sample(self):
        rss, hwm = memory()
        self.peak = max(self.peak, rss, hwm if hwm > self.initial_peak else 0)
        if self.peak > self.options.max_rss_mb:
            self.reason = f"RSS {self.peak:.1f} MiB > {self.options.max_rss_mb} MiB"
        elif clock() - self.start > self.options.timeout:
            self.reason = f"timeout {self.options.timeout}s"

    def watch(self):
        while not self.stop.wait(0.02):
            self.sample()
            if self.reason and self.signal is not None:
                self.signal[:] = [memory()[0], self.peak]

    def check(self):
        self.sample()
        if self.reason:
            raise RuntimeError(self.reason)

    def finish(self, row):
        self.stop.set()
        self.thread.join()
        self.sample()
        elapsed = clock() - self.start
        final_rss, process_peak = memory()
        row.update(
            seconds=round(elapsed, 3),
            cpu_pct=round(100 * (time.process_time() - self.cpu) / elapsed, 2),
            rss=round(final_rss, 2),
            peak=round(max(final_rss, self.peak), 2),
            process_peak=round(process_peak, 2),
        )


@contextmanager
def heartbeat(values):
    loop = asyncio.get_running_loop()

    def tick(due):
        nonlocal handle
        values.append(max(0, clock() - due) * 1000)
        handle = loop.call_later(0.02, tick, clock() + 0.02)

    handle = loop.call_later(0.02, tick, clock() + 0.02)
    try:
        yield
    finally:
        handle.cancel()


def disk(root):
    def size(files):
        return round(sum(p.stat().st_size for p in files if p.is_file()) / MIB, 3)

    return {
        k: size(root.glob(pattern))
        for k, pattern in [
            ("db", "business.db*"),
            ("fts", "fts.sqlite3*"),
            ("qdrant", "qdrant/**/*"),
        ]
    }


def config(root, mode, dim):
    key = "mock-only" if mode == "hybrid" else None
    return Settings(
        _env_file=None,
        db_backend="sqlite",
        sqlite_path=root / "business.db",
        app_env="benchmark",
        rag_bm25_index_path=root / "fts.sqlite3",
        qdrant_local_path=root / "qdrant",
        qdrant_url=None,
        qdrant_api_key=None,
        qdrant_collection="offline_capacity",
        ai_api_key=None,
        embedding_api_key=key,
        embedding_dimension=dim,
        embedding_base_url="https://mock.invalid",
        rerank_api_key=key,
        rerank_base_url="https://mock.invalid/rerank",
        embedding_batch_size=32,
        embedding_max_batch_chars=24000,
        embedding_max_concurrency=2,
        embedding_max_retries=0,
        rag_max_worker_threads=2,
        rerank_refusal_threshold=0.35,
        rrf_k=60,
    )


class Bench:
    def __init__(self, options, mode, root):
        self.options = options
        self.mode = mode
        self.root = root
        self.settings = config(root, mode, options.embedding_dim)
        self.db = DatabaseManager(self.settings)
        self.api = MockAPI(options.embedding_dim if mode == "hybrid" else 1)
        self.lengths = []
        self.hashes = set()
        self.duplicates = 0
        self.total_children = 0

    async def search(self, item, broken=False):
        query, tag, target = item
        times = []
        transport = self.api.transport(times)
        if broken:
            transport = httpx.MockTransport(lambda req: httpx.Response(503))
        start = clock()
        async with self.db.sessionmaker() as db:
            hits = await retrieve_evidence(
                db,
                query=query,
                wound_type=tag,
                top_k=5,
                settings=self.settings,
                transport=transport,
            )
        wall = 1000 * (clock() - start)
        ids = [h.doc_id for h in hits]
        return dict(
            query=query,
            wound=tag,
            expected=target,
            returned=ids,
            rank=ids.index(target) + 1 if target in ids else 0,
            path=hits[0].retrieval_mode if hits else "empty",
            wall_ms=round(wall, 4),
            mock_external_api_ms=round(sum(times), 4),
            local_ms=round(wall - sum(times), 4),
            calls=len(times),
        )

    async def measure(self, guard, items, width):
        jobs = iter([items[i % len(items)] for i in range(self.options.queries)])

        async def worker():
            results = []
            for item in jobs:
                guard.check()
                try:
                    results.append(await self.search(item))
                except Exception as e:
                    results.append(dict(error=type(e).__name__, query=item[0], expected=item[2]))
            return results

        tasks = [asyncio.create_task(worker()) for _ in range(width)]
        try:
            groups = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        data = [x for group in groups for x in group]
        ok = [r for r in data if "error" not in r]
        return dict(
            samples=data,
            success_pct=round(100 * len(ok) / len(data), 2),
            local=stats([r["local_ms"] for r in ok]),
            mock=stats([r["mock_external_api_ms"] for r in ok]),
            wall=stats([r["wall_ms"] for r in ok]),
            paths=dict(Counter(r["path"] for r in ok)),
        )

    async def inventory(self, row):
        async with self.db.sessionmaker() as db:
            count = await db.scalar(select(func.count(KnowledgeDoc.id)))
            sizes = dict(
                (
                    await db.execute(
                        select(KnowledgeChunk.chunk_role, func.count()).group_by(
                            KnowledgeChunk.chunk_role
                        )
                    )
                ).all()
            )
            indexed = await db.scalar(
                select(func.count(KnowledgeDoc.id)).where(KnowledgeDoc.vector_status == "INDEXED")
            )
        row.update(
            docs=count,
            parents=sizes.get("PARENT", 0),
            children=sizes.get("CHILD", 0),
            indexed=indexed,
            duplicates=self.duplicates,
            unique_sha=len(self.hashes),
        )
        if self.lengths and count:
            row.update(
                chars=[min(self.lengths), max(self.lengths)],
                avg_children=round(row["children"] / count, 2),
            )
        row["disk"] = disk(self.root)

    async def stage(self, guard, row, checkpoint):
        goal = row["target"]
        previous = len(self.lengths)
        sync = []
        writes = []
        orig = MedicalBM25Index.sync_from_db
        write = MedicalBM25Index._write_batch

        async def timed(index, *args, **kwargs):
            start = clock()
            try:
                return await orig(index, *args, **kwargs)
            finally:
                sync.append(clock() - start)

        def tracked(index, docs, chunks):
            writes.append(len(docs))
            return write(index, docs, chunks)

        durations = []
        mock = []
        beat = []
        row["phase"] = "import"
        with (
            patch.object(MedicalBM25Index, "sync_from_db", timed),
            patch.object(MedicalBM25Index, "_write_batch", tracked),
            heartbeat(beat),
        ):
            for i in range(previous, goal):
                guard.check()
                metadata, body = paper(i)
                content = body.encode()
                self.hashes.add(hashlib.sha256(content).digest())
                t = clock()
                async with self.db.sessionmaker() as db:
                    result = await ingest_document(
                        db,
                        filename=f"paper-{i}.md",
                        content_bytes=content,
                        metadata=metadata,
                        settings=self.settings,
                        transport=self.api.transport(mock),
                    )
                durations.append(clock() - t)
                self.duplicates += int(result.deduplicated)
                self.lengths.append(len(body))
                self.total_children += result.child_chunks
                if (
                    result.doc_id != i + 1
                    or result.deduplicated
                    or not 50 <= result.child_chunks <= 80
                ):
                    raise RuntimeError(f"invalid document {i + 1}: {result}")
                if self.mode == "hybrid" and result.vector_status != "INDEXED":
                    raise RuntimeError(f"vector failure at doc {i + 1}")
                if (i + 1) % 25 == 0:
                    print(
                        self.mode,
                        goal,
                        i + 1,
                        "papers",
                        round(sum(durations), 1),
                        "s",
                        round(memory()[0]),
                        "MiB",
                        flush=True,
                    )
        row.update(
            import_s=round(sum(durations), 3),
            mean_doc_ms=round(1000 * mean(durations), 2),
            last5=stats([1000 * d for d in durations[-5:]]),
            last5_ms=[round(d * 1000, 3) for d in durations[-5:]],
            sync_s=round(sum(sync), 3),
            sync_docs=sum(writes),
            import_mock_s=round(sum(mock) / 1000, 3),
            import_beat=stats(beat),
        )
        await self.inventory(row)
        if (
            row["docs"] != goal
            or row["children"] != self.total_children
            or len(self.hashes) != goal
        ):
            raise RuntimeError("Corpus counts disagree")
        if self.mode == "hybrid":
            store = get_vector_store(self.settings)
            row["points"] = await run_blocking(
                store._call,
                lambda client: (
                    client.count(collection_name=self.settings.qdrant_collection, exact=True).count
                ),
            )
            if row["points"] != row["children"]:
                raise RuntimeError("Qdrant point count mismatch")
        guard.check()
        row["phase"] = "single"
        items = queries(goal)
        row["single"] = await self.measure(guard, items, 1)
        row["phase"] = "concurrent"
        busy = []
        with heartbeat(busy):
            row["concurrent"] = await self.measure(guard, items, self.options.concurrency)
        row["query_beat"] = stats(busy)
        unique = {x["query"]: x for x in reversed(row["single"]["samples"])}
        positives = [r for r in unique.values() if r["expected"]]
        negatives = [r for r in unique.values() if not r["expected"]]
        row["quality"] = dict(
            positive=len(positives),
            negative=len(negatives),
            recall=round(mean(int(bool(r.get("rank"))) for r in positives), 4)
            if positives
            else None,
            mrr=round(mean(1 / r["rank"] if r.get("rank") else 0 for r in positives), 4)
            if positives
            else None,
            false_rate=round(mean(int(bool(r["returned"])) for r in negatives), 4)
            if negatives and all("returned" in r for r in negatives)
            else None,
        )
        first = next(it for it in items if it[2])
        row["offline"] = await self.search(first, broken=True)
        row["warm_rss"] = round(memory()[0], 2)
        row["phase"] = "restart"
        checkpoint(
            dict(
                row,
                peak=round(guard.peak, 2),
                rss=row["warm_rss"],
                cpu_pct=round(100 * (time.process_time() - guard.cpu) / (clock() - guard.start), 2),
            )
        )
        guard.check()
        await run_blocking(close_bm25_index)
        await run_blocking(close_vector_stores)
        gc.collect()
        t = clock()
        writes.clear()
        with patch.object(MedicalBM25Index, "_write_batch", tracked):
            row["cold_query"] = await self.search(first)
        row["restart_ms"] = round(1000 * (clock() - t), 2)
        row["restart_docs"] = sum(writes)
        row["restart_rss"] = round(memory()[0], 2)
        guard.check()
        if self.mode == "hybrid":
            reopened = get_vector_store(self.settings)
            row["reopened_points"] = await run_blocking(
                reopened._call,
                lambda client: (
                    client.count(collection_name=self.settings.qdrant_collection, exact=True).count
                ),
            )
            if row["reopened_points"] != row["children"]:
                raise RuntimeError("Qdrant point count mismatch on restart")
        row["phase"] = "finished"


async def run_mode(options, mode, root, checkpoint, signal=None):
    root.mkdir(parents=True, exist_ok=True)
    start_workers(2)
    bench = Bench(options, mode, root)
    try:
        async with bench.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        for goal in options.stages:
            guard = Guard(options)
            guard.signal = signal
            row = {"mode": mode, "target": goal, "phase": "start"}
            checkpoint(row)
            guard.thread.start()
            try:
                guard.check()
                await bench.stage(guard, row, checkpoint)
            except Exception as exc:
                row["stop"] = f"{type(exc).__name__}: {exc}"[:300]
                if "docs" not in row:
                    await bench.inventory(row)
            finally:
                guard.finish(row)
                if guard.reason:
                    row["stop"] = guard.reason
                checkpoint(row)
            if "stop" in row:
                break
    finally:
        await bench.db.close()
        await run_blocking(close_bm25_index)
        await run_blocking(close_vector_stores)
        await stop_workers()


def child(options, mode, root, channel, signal):
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(30))
    try:
        asyncio.run(run_mode(options, mode, root, channel.send, signal))
    finally:
        channel.close()


def parse(args=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stages", default="100,300,500,800,1000")
    p.add_argument("--modes", default="bm25,hybrid")
    p.add_argument("--embedding-dim", type=int, default=1024)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--queries", type=int, default=30)
    p.add_argument("--max-rss-mb", type=float, default=2800)
    p.add_argument("--timeout", type=float, default=900, help="Seconds per stage")
    p.add_argument("--keep-temp", action="store_true")
    p.add_argument("--report-md", type=Path, default=Path("docs/RAG_CAPACITY_BENCHMARK.md"))
    p.add_argument("--report-json", type=Path)
    opts = p.parse_args(args)
    opts.stages = [int(x) for x in opts.stages.split(",")]
    opts.modes = opts.modes.split(",")
    if (
        opts.stages != sorted(set(opts.stages))
        or min(opts.stages) < 1
        or set(opts.modes) - {"bm25", "hybrid"}
    ):
        p.error("Expected ascending positive stages and bm25/hybrid modes")
    if not all(
        math.isfinite(v) and v > 0
        for v in (opts.queries, opts.concurrency, opts.embedding_dim, opts.max_rss_mb, opts.timeout)
    ):
        p.error("Limits must be positive")
    if max(opts.stages) >= 100 and opts.embedding_dim != 1024:
        p.error("Capacity runs require 1024 dimensions")
    opts.report_json = opts.report_json or opts.report_md.with_suffix(".json")
    return opts


def save(options, data):
    for file, body in (
        (options.report_json, json.dumps(data, ensure_ascii=False, indent=2)),
        (options.report_md, render(data)),
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body + "\n", encoding="utf8")


def main():
    options = parse()
    data = dict(
        environment=environment(),
        parameters={k: v for k, v in vars(options).items() if not k.startswith("report")},
        rows=[],
    )
    print(data["environment"], flush=True)
    ctx = multiprocessing.get_context("spawn")
    for mode in options.modes:
        with workspace(options.keep_temp) as root:
            receive, send = ctx.Pipe(duplex=False)
            signal = ctx.Array("d", 2)
            proc = ctx.Process(target=child, args=(options, mode, root, send, signal))
            proc.start()
            send.close()
            alarm = None
            try:
                while True:
                    if receive.poll(0.2):
                        try:
                            row = receive.recv()
                        except EOFError:
                            break
                        if row["phase"] == "start":
                            data["rows"].append(row)
                        else:
                            data["rows"][-1] = row
                        save(options, data)
                        print(mode, row["target"], row["phase"], row.get("stop", ""), flush=True)
                    if signal[0]:
                        alarm = alarm or clock()
                        if clock() - alarm > 3 and proc.is_alive():
                            proc.terminate()
                            row = data["rows"][-1]
                            reason = "RSS" if signal[1] > options.max_rss_mb else "timeout"
                            row["stop"] = f"{reason} watchdog, grace expired"
                            row["last_sample_mb"] = signal[0]
                            row["peak"] = signal[1]
                            save(options, data)
                            break
            finally:
                receive.close()
                proc.join(5)
                if proc.is_alive():
                    proc.terminate()
                    proc.join()
            if proc.exitcode and not (data["rows"] and data["rows"][-1].get("stop")):
                raise RuntimeError(f"Worker exited with code {proc.exitcode}")


@contextmanager
def workspace(keep=False):
    if keep:
        path = Path(tempfile.mkdtemp(prefix="rag-capacity-"))
        print("Kept:", path, flush=True)
        yield path
    else:
        with tempfile.TemporaryDirectory(prefix="rag-capacity-") as path:
            yield Path(path)


def fmt(v):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return str(v)


def pair(d, *keys):
    return " / ".join(fmt((d or {}).get(k)) for k in keys)


def table(out, headers, rows):
    out.extend(["", "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)])
    for values in rows:
        out.append("| " + " | ".join(fmt(v) for v in values) + " |")
    out.append("")


def summarize(out, rows, label, width, params):
    out.extend([f"## {label} 阶梯结果", ""])
    for r in rows:
        if r.get("stop"):
            reason = r["stop"]
            if r.get("peak", 0) > params["max_rss_mb"]:
                reason = f"峰值 {fmt(r['peak'])} MiB 超过 {params['max_rss_mb']:g} MiB 保护线"
                if "grace expired" in r["stop"]:
                    reason += "，超过 3 秒宽限后由父进程终止。CPU 仅统计到上次检查点"
                    if "or timeout" in r["stop"]:
                        reason += "。原始日志中 watchdog 后的数值是最后采样的 RSS，触发依据为峰值"
            later = [str(n) for n in params["stages"] if n > r["target"]]
            out.extend(
                [
                    f"**保护停止**　目标 {r['target']} 篇，阶段 {r['phase']}。{reason}。"
                    "缺失测量用破折号表示。"
                    + ("、".join(later) + " 篇档未执行。" if later else ""),
                    "",
                ]
            )
    out.append("### 语料与分批构建")
    table(
        out,
        ["目标", "文献", "PARENT", "CHILD", "每篇 CHILD", "字符范围", "去重", "实存向量点"],
        [
            [
                r["target"],
                r.get("docs"),
                r.get("parents"),
                r.get("children"),
                r.get("avg_children"),
                "–".join(map(str, r.get("chars", []))),
                r.get("duplicates"),
                r.get("points"),
            ]
            for r in rows
        ],
    )
    out.append(
        "导入秒数是本档新增文献的 ingest_document 调用之和。"
        "同步与模拟服务耗时已包含在导入时间内。单篇样本取本档最后五篇，P95 为其中最大值。"
    )
    table(
        out,
        [
            "篇数",
            "导入 s",
            "每篇 ms",
            "末五篇中位 / P95 ms",
            "FTS 同步 s",
            "FTS 写入篇次",
            "导入 Mock s",
            "阶段 s",
            "CPU %",
        ],
        [
            [
                r["target"],
                r.get("import_s"),
                r.get("mean_doc_ms"),
                pair(r.get("last5"), "median", "p95"),
                r.get("sync_s"),
                r.get("sync_docs"),
                r.get("import_mock_s"),
                r.get("seconds"),
                r.get("cpu_pct"),
            ]
            for r in rows
        ],
    )
    out.append("### 检索与拒答")
    out.append(
        "延迟单位为 ms，每格按均值 / P95 展示。成功率按未抛出异常的请求计，"
        "拒答也计成功。JSON 的 paths 和返回 ID 可区分空命中、混合命中与降级。"
    )
    table(
        out,
        ["篇数", "协程", "本地", "Mock", "端到端", "成功率 %", "Hybrid 命中 / 空结果"],
        [
            [
                r["target"],
                n,
                pair(run.get("local"), "mean", "p95"),
                pair(run.get("mock"), "mean", "p95"),
                pair(run.get("wall"), "mean", "p95"),
                run["success_pct"],
                f"{sum(v for k, v in run['paths'].items() if k.startswith('hybrid'))} / "
                f"{run['paths'].get('empty', 0)}",
            ]
            for r in rows
            for n, key in [(1, "single"), (width, "concurrent")]
            if (run := r.get(key))
        ],
    )
    table(
        out,
        ["篇数", "目标 / 无关", "Recall@5", "MRR@5", "误召回率", "降级路径", "目标排名"],
        [
            [
                r["target"],
                pair(q, "positive", "negative"),
                q["recall"],
                q["mrr"],
                q["false_rate"],
                r["offline"]["path"],
                r["offline"]["rank"],
            ]
            for r in rows
            if (q := r.get("quality"))
        ],
    )
    out.append("### 内存、磁盘与恢复")
    out.append(
        "容量单位为 MiB。热态取检索完成后、关闭索引前的 RSS。"
        "恢复耗时涵盖重开索引及首查，不含关闭、垃圾回收和 Python 进程启动。"
    )
    table(
        out,
        [
            "篇数",
            "热态 RSS",
            "阶段峰值",
            "进程峰值",
            "重开首查 ms",
            "恢复后 RSS",
            "FTS 重写篇次",
            "重开向量点",
        ],
        [
            [
                r["target"],
                r.get("warm_rss"),
                r.get("peak"),
                r.get("process_peak"),
                r.get("restart_ms"),
                r.get("restart_rss"),
                r.get("restart_docs"),
                r.get("reopened_points"),
            ]
            for r in rows
        ],
    )
    table(
        out,
        [
            "篇数",
            "业务库",
            "FTS5",
            "Qdrant",
            "合计",
            "导入抖动 P95 / 最大 ms",
            "并发抖动 P95 / 最大 ms",
        ],
        [
            [
                r["target"],
                d["db"],
                d["fts"],
                d["qdrant"],
                sum(d.values()),
                pair(r.get("import_beat"), "p95", "max"),
                pair(r.get("query_beat"), "p95", "max"),
            ]
            for r in rows
            if (d := r.get("disk"))
        ],
    )


def verdict(rows, limit):
    complete = [r for r in rows if r["phase"] == "finished" and not r.get("stop")]
    if not complete:
        return ["未完成"] * 7
    r = complete[-1]
    rss = max(r["warm_rss"], r["restart_rss"])
    p95 = r["concurrent"]["local"]["p95"] if r["concurrent"]["local"] else math.inf

    def check(value, target):
        return f"{fmt(value)} {'通过' if value <= target else '超标'}"

    return [
        r["docs"],
        r["children"],
        check(p95, limit),
        check(rss, 1536),
        check(r["peak"], 2560),
        f"{fmt(r['restart_ms'])} ms",
        "达到"
        if r["docs"] == 1000
        and 50000 <= r["children"] <= 80000
        and rss <= 1536
        and r["peak"] <= 2560
        and p95 <= limit
        and r["concurrent"]["success_pct"] == 100
        else "未验证达标",
    ]


def interpretation(out, groups):
    out.extend(["## 部署判断与瓶颈", ""])
    bm = groups.get("bm25", [])
    hy = groups.get("hybrid", [])
    if bm and verdict(bm, 500)[-1] == "达到":
        out.append(
            "**BM25-Only 可作为千篇库的首选基线。** "
            "本机通过容量、并发延迟和内存门槛。主机没有限制到 2 核 4 GiB，"
            "SQLite 也没有云 MySQL 的网络往返，现有生产机是否达标仍需限额复测。"
        )
    elif bm:
        out.append("本轮尚未验证 BM25-Only 在千篇规模同时满足全部容量指标。")
    if hy:
        out.append("")
        slow = [
            r
            for r in hy
            if r.get("concurrent", {}).get("local") and r["concurrent"]["local"]["p95"] > 1000
        ]
        big = [r for r in hy if r.get("peak", 0) > 2560]
        high = [r for r in hy if max(r.get("warm_rss", 0), r.get("restart_rss", 0)) > 1536]
        for name, subset in [("并发 P95", slow), ("常驻 RSS", high), ("峰值 RSS", big)]:
            if subset:
                out.append(f"- Hybrid 的{name} 首次超标出现在 {subset[0]['target']} 篇档。")
        if slow or big or high:
            out.extend(
                [
                    "",
                    "**不建议在 2C4G 的应用进程内承载千篇混合索引。** "
                    "保留混合检索时，先在同机部署独立 Docker Qdrant Server，"
                    "设置 `QDRANT_URL=http://127.0.0.1:6333`、"
                    "`QDRANT_ON_DISK=true` 和 `QDRANT_QUANTIZATION_ENABLED=true`。"
                    "新建集合后重新建向量并核对点数。对容器设置资源限制，合并测量服务与容器的"
                    "内存、页缓存、磁盘 I/O 以及告警延迟。若同机仍然超标，分机部署或保持 BM25。"
                    "本轮未运行 Docker，不能据此保证 INT8 的速度、召回或内存。",
                ]
            )
        if any(r.get("points", 0) > 20000 for r in hy):
            out.extend(
                [
                    "",
                    "**嵌入式路径。** 本机客户端在超过 20,000 点后发出本地模式规模警告。"
                    "本轮版本的 `LocalCollection.load_vectors` 先解出 Python 列表，"
                    "再构造 NumPy 数组。"
                    "追加向量还可能调用 np.resize 扩容。向量净载荷仅按 1,024 维 float32 估算时，"
                    "每万点约 39.06 MiB，不能用这个数预测进程峰值。"
                    "余弦计算涉及向量范数与点积，应用 vector_store.py 的 "
                    "_local_io 锁还将本地调用串行化。"
                    "这些是源码可见的开销来源，未对各项做独立因果拆分。",
                ]
            )
        complete = [r for r in hy if "sync_docs" in r]
        if complete and sum(r["sync_docs"] for r in complete) > complete[-1]["docs"]:
            out.extend(
                [
                    "",
                    "**增量同步有额外写入。** "
                    f"Hybrid 累计导入 {complete[-1]['docs']} 篇，"
                    f"仅导入阶段 FTS 就写入 {sum(r['sync_docs'] for r in complete)} 篇次。"
                    "连续导入两篇即可复核。ingestion.py 在向量化前同步 BM25，"
                    "之后更新 vector_status 等字段。bm25_index.py 的 _touch_documents "
                    "将文献修改计入 content_version，下一次同步会重写上一文献。"
                    "建议主控单独审计纯向量状态更新是否应使文本索引失效。",
                ]
            )
    observed = [r for rows in groups.values() for r in rows if "quality" in r]
    if observed:
        recovered = sum(
            r["offline"]["path"] == "bm25_offline" and r["offline"]["rank"] > 0 for r in observed
        )
        out.extend(
            [
                "",
                "**恢复、降级与召回。** "
                f"{sum(r.get('restart_docs') == 0 for r in observed)} 档重开后实测 FTS 写入为零。"
                f"{recovered}"
                f" / {len(observed)} 档离线路径命中指定目标。"
                "质量结果只适用于固定小样本。问题与主题共享术语，模板语料更容易通过关键词定位，"
                "5 条负例不足以推断开放域误召回概率。",
            ]
        )
        for key, label in [("import_beat", "导入"), ("query_beat", "并发检索")]:
            values = [r[key]["max"] for r in observed if r.get(key)]
            if values:
                out.append(f"- {label}期间最大额外心跳延迟为 {fmt(max(values))} ms。")
        out.append("")
        out.append(
            "心跳持续运行仍可能错过 20 ms 周期。未给定抖动合格线，"
            "建议对高峰导入限流，并在同等资源下混合回放传感器、告警与 SOS。"
        )
    out.append("")


def render(data):
    env, p = data["environment"], data["parameters"]
    width = p["concurrency"]
    labels = {"bm25": "BM25-Only", "hybrid": "Hybrid · 嵌入式 Qdrant"}
    groups = {mode: [r for r in data["rows"] if r["mode"] == mode] for mode in p["modes"]}
    out = [
        "# 独立医学知识库离线阶梯容量实测",
        "",
        f"采集开始于 {env['utc']}。"
        f"主机为 {env['os']}，{env['cores']} 个逻辑处理器，物理内存 {env['ram_mb']} MiB。"
        f"Python {env['python']}，SQLite {env['sqlite']}，qdrant-client {env['qdrant']}，"
        f"NumPy {env['numpy']}。",
        "",
        "## 容量判定",
        "",
        f"按各模式最后一个完整档对照。目标为 1,000 篇、50,000～80,000 个 CHILD，{width} 协程"
        "本地 P95 分别不高于 500 / 1,000 ms。常驻取热态与重开后两者较高值，"
        "上限 1,536 MiB，阶段峰值上限 2,560 MiB。中止档的实际超限另列。",
    ]
    table(
        out,
        ["模式", "完整档", "CHILD", "并发 P95 ms", "常驻 MiB", "峰值 MiB", "恢复", "千篇目标"],
        [[labels[m], *verdict(rows, 500 if m == "bm25" else 1000)] for m, rows in groups.items()],
    )
    for r in data["rows"]:
        if r.get("stop") and r.get("peak", 0) > p["max_rss_mb"]:
            out.extend(
                [
                    f"**{labels[r['mode']]} 在 {r['target']} 篇档触发内存保护。** "
                    f"实测峰值 {fmt(r['peak'])} MiB。该档未完成，不能据此确认更大容量。",
                    "",
                ]
            )
    interpretation(out, groups)
    for mode, rows in groups.items():
        summarize(out, rows, labels[mode], width, p)
    out.extend(
        [
            "## 复核方法与边界",
            "",
            f"- 阶梯按 {', '.join(map(str, p['stages']))} 篇累进。每种模式独立进程和临时目录。"
            "真实 SQLite 业务库开启外键，按 ORM 建表。FTS5 和嵌入式 Qdrant 都使用磁盘路径。"
            "磁盘量按逻辑文件字节汇总，包含 WAL、SHM 和本地集合目录。",
            f"- 固定种子 {env['seed']}。中英文学术语料包含摘要、方法、结果、讨论、建议五节。"
            "主题、材料、病例参数、作者、年份、DOI 与段落顺序按文献生成。"
            "保留全文，逐篇调用正式入口。"
            "合成观察数据只用于负载测试，不能用作临床依据。",
            "- 前 20 篇各有一个预标注主题，查询不携带文献 ID。文献 ID 按空库入库次序校验。"
            "另有 5 个无关问题。wound_type 参与原有加权，不作硬过滤。"
            "质量统计取单协程每个不同问题第一次结果。Recall@5 按目标文献是否出现计算，"
            "MRR@5 按首次命中的倒数排名计算，未命中计零。无关问题返回任一分块即计误召回。",
            f"- 单协程与 {width} 协程各执行 {p['queries']} 次，固定洗牌后循环取样。"
            "P95 采用最近秩法。延迟从打开查询会话到关闭，包含池等待和索引检查。"
            "本地时间逐请求从端到端耗时中扣除自身 MockTransport 内部时间，再算分位数。"
            "Mock 时间含解析、模拟推理和响应 JSON 序列化。客户端构造、解码以及并发排队仍计入本地。",
            f"- Mock 以英文词、医学数字、中文二元组和少量同义词做确定性特征哈希，"
            f"投影到 {p['embedding_dim']} 维稠密单位向量。真实执行向量落盘和余弦查询。"
            "精排按词元覆盖率，沿用 0.35 门槛。两种 Mock 均不读取答案或文献 ID。"
            "降级单独对一个目标问题模拟 HTTP 503，BM25 模式本身不请求外部服务。",
            "- 线上需另加 Embedding 和可选 Rerank 两次串行往返、推理与重试。"
            "例如每次网络 RTT 若为 50 ms，两次只算网络就需约 100 ms。这里没有实测任何公网 RTT。",
            f"- 进程每 20 ms 采样真实工作集及系统高水位，阶段有新高水位时计入峰值。"
            f"RSS 护栏 {p['max_rss_mb']:g} MiB，单档超时 {p['timeout']:g} 秒。"
            "先停止后续工作，原生调用仍未退出时由父进程在 3 秒宽限期后终止。"
            "CPU 为阶段进程用户态与内核态时间之和除以墙钟时间，100% 相当于占满一核。",
            "- 模拟重启先关闭两个索引并回收对象，再执行正式首查。"
            "操作系统页缓存和 Python 运行时保留。"
            "心跳为独立 20 ms 定时回调，抖动只计超过预定时间的部分。"
            "本实验未测真实 SOS、WebSocket、云 MySQL、外部模型或生产并发用户。",
            "",
            "## 复现",
            "",
            "```powershell",
            "uv run python scripts/benchmark_rag_capacity.py "
            f"--stages {','.join(map(str, p['stages']))} --modes {','.join(p['modes'])} "
            f"--embedding-dim {p['embedding_dim']} --concurrency {width} --queries {p['queries']} "
            f"--max-rss-mb {p['max_rss_mb']:g} --timeout {p['timeout']:g} "
            "--report-md docs/RAG_CAPACITY_BENCHMARK.md",
            "```",
            "",
            "同名 JSON 保存逐查询耗时、目标、返回 ID、路径与末五篇样本。"
            "默认回收临时目录，显式传入 --keep-temp 才保留。",
        ]
    )
    return "\n".join(out)


if __name__ == "__main__":
    main()
