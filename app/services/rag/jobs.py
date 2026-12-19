"""Bounded in-process RAG jobs. SQL and Qdrant remain the durable source of truth."""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from uuid import uuid4

from app.services.rag.schemas import RagProgress

Work = Callable[[RagProgress], Awaitable[None]]


class RagJobs:
    def __init__(self) -> None:
        self._slots = asyncio.Semaphore(2)
        self._tasks: set[asyncio.Task[None]] = set()
        self._active: dict[str, RagProgress] = {}
        self._recent: OrderedDict[str, RagProgress] = OrderedDict()
        self._closed = False

    def submit(
        self, work: Work, doc_id: int | None = None, *, on_done: Callable[[], None] | None = None
    ) -> RagProgress:
        if self._closed or len(self._tasks) >= 8:
            raise asyncio.QueueFull
        key = uuid4().hex
        job = RagProgress(job_id=key, doc_id=doc_id)
        self._active[key] = job
        task = asyncio.create_task(self._run(key, job, work), name=f"rag-{key}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if on_done is not None:
            task.add_done_callback(lambda _: on_done())
        return job.model_copy()

    async def _run(self, key: str, job: RagProgress, work: Work) -> None:
        try:
            async with self._slots:
                await work(job)
                job.stage = "FAILED" if job.error else "COMPLETED"
        except asyncio.CancelledError:
            job.stage = "FAILED"
            job.error = "任务中断，可重新提交"
            raise
        except Exception:
            job.stage = "FAILED"
            job.error = "文献处理失败，请核对文件或稍后重试"
        finally:
            self._active.pop(key, None)
            self._recent[key] = job
            if len(self._recent) > 500:
                self._recent.popitem(last=False)

    def get(self, key: str) -> RagProgress | None:
        job = self._active.get(key) or self._recent.get(key)
        return job.snapshot() if job else None

    def active(self, doc_id: int) -> RagProgress | None:
        return next(
            (j for j in self._active.values() if j.doc_id == doc_id and j.stage != "QUEUED"), None
        )

    async def close(self) -> None:
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active.clear()
