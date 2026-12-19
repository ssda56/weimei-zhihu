"""Process-local executor for blocking RAG work, separate from clinical I/O."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import lru_cache, partial

from app.core.config import get_settings

_pool: ThreadPoolExecutor | None = None
_size = 0


def start_workers(size: int) -> None:
    global _pool, _size
    if _pool is None:
        _size = size
        _pool = ThreadPoolExecutor(max_workers=size, thread_name_prefix="rag")


@lru_cache(maxsize=4)
def _capacity(loop: asyncio.AbstractEventLoop, size: int) -> asyncio.Semaphore:
    # Keep pending work outside the executor's unbounded internal queue.
    return asyncio.Semaphore(size * 2)


async def run_blocking[**P, T](fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    if _pool is None:
        start_workers(get_settings().rag_max_worker_threads)
    call = partial(copy_context().run, fn, *args, **kwargs)
    assert _pool is not None
    loop = asyncio.get_running_loop()
    async with _capacity(loop, _size):
        future = loop.run_in_executor(_pool, call)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # A running sqlite/Qdrant operation must finish before its handle is closed.
            await asyncio.gather(future, return_exceptions=True)
            raise


async def stop_workers() -> None:
    global _pool
    pool, _pool = _pool, None
    if pool:
        _capacity.cache_clear()
        await asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True)
