"""Async time-queue task scheduler.

A min-heap keyed on `fire_at` (epoch seconds). The run loop sleeps until the
next item is due, waking early if a sooner task is added in the meantime.

Restart safety: on startup, `restore()` pulls all unfired tasks back from
SQLite so a hub crash doesn't lose your queue.
"""
from __future__ import annotations

import asyncio
import heapq
import logging
import time
from typing import Awaitable, Callable, Optional

from .persistence import Store

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, store: Store,
                 on_fire: Callable[[dict], Awaitable[None]]):
        self.store = store
        self.on_fire = on_fire
        self._heap: list[tuple[int, int, dict]] = []   # (fire_at, id, task)
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()

    async def add(self, description: str, fire_at: int, priority: int = 1,
                  speaker: Optional[str] = None,
                  source: str = "transcript") -> int:
        task_id = self.store.add_task(description, fire_at, priority,
                                      speaker, source)
        task = {
            "id": task_id, "description": description, "fire_at": fire_at,
            "priority": priority, "speaker": speaker, "source": source,
        }
        async with self._lock:
            heapq.heappush(self._heap, (fire_at, task_id, task))
            self._wake.set()
        log.info("Scheduled #%d at %s : %s", task_id,
                 time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fire_at)),
                 description)
        return task_id

    async def restore(self) -> int:
        """Pull unfired tasks from SQLite back into the in-memory heap."""
        rows = self.store.pending_tasks()
        async with self._lock:
            for r in rows:
                heapq.heappush(self._heap, (r["fire_at"], r["id"], r))
            if rows:
                self._wake.set()
        return len(rows)

    async def run(self) -> None:
        while True:
            async with self._lock:
                next_fire = self._heap[0][0] if self._heap else None

            # No work? Sleep until something arrives.
            if next_fire is None:
                self._wake.clear()
                await self._wake.wait()
                continue

            wait = next_fire - time.time()
            if wait > 0:
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=wait)
                    self._wake.clear()
                    continue   # re-check: maybe a sooner task was added
                except asyncio.TimeoutError:
                    pass       # time's up - fall through to fire

            async with self._lock:
                if not self._heap:
                    continue
                fire_at, task_id, task = self._heap[0]
                if fire_at > time.time() + 0.05:
                    continue   # not yet
                heapq.heappop(self._heap)

            try:
                await self.on_fire(task)
            except Exception:
                log.exception("on_fire failed for task %s", task)
            finally:
                self.store.mark_fired(task_id)
