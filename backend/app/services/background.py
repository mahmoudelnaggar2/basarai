"""Work that goes on after the request that asked for it has ended (ADR-0002).

It runs on the app's event loop, so a restart ends it. Work left unfinished is
never started again, because a Provider may already have charged for it.
"""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

# The event loop keeps only weak references to tasks, so they are held here.
_running: set[asyncio.Task] = set()


def start(work: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
    """Run `work` on its own, whatever happens to the request that started it."""
    task = asyncio.create_task(work, name=name)
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


async def finish_or_stop(grace_seconds: float) -> None:
    """On shutdown: let nearly finished work end, then stop the rest."""
    if _running:
        await asyncio.wait(_running, timeout=grace_seconds)
    unfinished = list(_running)
    for task in unfinished:
        logger.warning("stopped by shutdown: %s", task.get_name())
        task.cancel()
    await asyncio.gather(*unfinished, return_exceptions=True)
