"""Background scheduler that checks every monitor that is not paused.

The scheduler runs inside the application's event loop. A short control loop
reads the monitors from the database every ``tick_seconds`` (or right away when
:meth:`Scheduler.wake` is called) and starts one independent task per due check,
so a slow address never delays the checks of other monitors.

Timing rules:

* a monitor the scheduler has not seen yet (just added, just resumed, or present
  in the database when the service starts) is due immediately, so its first check
  comes within ``tick_seconds`` (well under 2 s);
* afterwards a monitor is due ``interval_seconds`` after its previous check
  started; a monitor never has two checks in flight at once;
* paused monitors are not checked. Pausing cancels a check in flight when the
  caller uses :meth:`Scheduler.cancel`; resuming makes the monitor due at once.

The schedule lives in memory only. After a restart every monitor is simply due
again, so checks go on by themselves without user action.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Self

import httpx

from pulseboard.checker import ProbeResult, make_client, probe
from pulseboard.db import Database

logger = logging.getLogger(__name__)

ProbeFunc = Callable[[str, float, httpx.AsyncClient | None], Awaitable[ProbeResult]]

DEFAULT_TICK_SECONDS = 0.5


class Scheduler:
    """Runs the checks of all monitors that are not paused."""

    def __init__(
        self,
        db: Database,
        *,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        probe_func: ProbeFunc = probe,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.tick_seconds = tick_seconds
        self._probe = probe_func
        self._clock = clock
        self._next_due: dict[int, float] = {}
        self._in_flight: dict[int, asyncio.Task[None]] = {}
        self._wake: asyncio.Event | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._client: httpx.AsyncClient | None = None

    # -- lifecycle -------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    async def start(self) -> None:
        """Start the control loop in the running event loop (idempotent)."""
        if self.running:
            return
        self._wake = asyncio.Event()
        self._client = make_client()
        self._loop_task = asyncio.create_task(self._run(), name="pulseboard-scheduler")

    async def stop(self) -> None:
        """Stop the control loop and cancel all checks in flight."""
        loop_task, self._loop_task = self._loop_task, None
        if loop_task is not None:
            loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop_task
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._in_flight.clear()
        self._next_due.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    # -- control from the API --------------------------------------------------------

    def wake(self) -> None:
        """Let the control loop look at the monitors right away."""
        if self._wake is not None:
            self._wake.set()

    def schedule_now(self, monitor_id: int) -> None:
        """Make a monitor due immediately (after adding or resuming it)."""
        self._next_due.pop(monitor_id, None)
        self.wake()

    def cancel(self, monitor_id: int) -> None:
        """Forget a monitor and cancel its check in flight (after pausing or deleting)."""
        self._next_due.pop(monitor_id, None)
        task = self._in_flight.pop(monitor_id, None)
        if task is not None:
            task.cancel()

    def in_flight(self) -> set[int]:
        """Ids of monitors whose check is currently running."""
        return set(self._in_flight)

    # -- internals -------------------------------------------------------------------

    async def _run(self) -> None:
        assert self._wake is not None
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # keep scheduling even if one round fails
                logger.exception("Scheduler round failed")
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.tick_seconds):
                    await self._wake.wait()

    async def _tick(self) -> None:
        monitors = await asyncio.to_thread(self.db.list_monitors)
        now = self._clock()
        active: set[int] = set()
        for mon in monitors:
            monitor_id = mon["id"]
            if mon["paused"]:
                # Forget the schedule so that resuming makes the monitor due at once.
                self.cancel(monitor_id)
                continue
            active.add(monitor_id)
            if monitor_id in self._in_flight:
                continue
            due = self._next_due.get(monitor_id)
            if due is None or due <= now:
                self._start_check(mon, now)
        for monitor_id in set(self._next_due) | set(self._in_flight):
            if monitor_id not in active:  # deleted (or paused, handled above)
                self.cancel(monitor_id)

    def _start_check(self, mon: dict[str, Any], now: float) -> None:
        monitor_id = mon["id"]
        self._next_due[monitor_id] = now + mon["interval_seconds"]
        task = asyncio.create_task(
            self._check(monitor_id, mon["url"], mon["timeout_seconds"]),
            name=f"pulseboard-check-{monitor_id}",
        )
        self._in_flight[monitor_id] = task
        task.add_done_callback(lambda t, mid=monitor_id: self._done(mid, t))

    def _done(self, monitor_id: int, task: asyncio.Task[None]) -> None:
        if self._in_flight.get(monitor_id) is task:
            del self._in_flight[monitor_id]
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "Check of monitor %s failed", monitor_id, exc_info=task.exception()
            )
        # A finished check may make the next one due soon; let the loop look.
        self.wake()

    async def _check(self, monitor_id: int, url: str, timeout_seconds: int) -> None:
        result = await self._probe(url, timeout_seconds, self._client)
        await asyncio.to_thread(
            self.db.record_check,
            monitor_id,
            result.ok,
            result.status_code,
            result.duration_ms,
            result.error,
            result.at,
        )
