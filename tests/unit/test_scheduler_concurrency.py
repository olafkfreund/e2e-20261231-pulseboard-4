# Criterion (AC#5): A slow address does not delay the checks of other monitors.
# Subtask: slow-monitor-no-delay-unit — a slow target must not delay the check
# of another monitor in Scheduler._tick.

import asyncio
from types import SimpleNamespace

from pulseboard.scheduler import Scheduler


class FakeDb:
    def __init__(self, monitors):
        self._monitors = monitors
        self.recorded = []

    def list_monitors(self):
        return list(self._monitors)

    def record_check(self, monitor_id, *args):
        self.recorded.append(monitor_id)


def _make_monitor(monitor_id, url):
    return {
        "id": monitor_id,
        "url": url,
        "paused": False,
        "interval_seconds": 60,
        "timeout_seconds": 10,
    }


def _result():
    return SimpleNamespace(
        ok=True, status_code=200, duration_ms=1, error=None, at="2026-01-01T00:00:00Z"
    )


def test_tick_slow_monitor_blocked_fast_monitor_still_checked():
    slow = _make_monitor(1, "http://slow.example")
    fast = _make_monitor(2, "http://fast.example")
    db = FakeDb([slow, fast])

    async def scenario():
        release_slow = asyncio.Event()
        fast_checked = asyncio.Event()

        async def fake_probe(url, timeout, client):
            if "slow" in url:
                await release_slow.wait()
            else:
                fast_checked.set()
            return _result()

        scheduler = Scheduler(db, probe_func=fake_probe)
        try:
            await scheduler._tick()
            await asyncio.wait_for(fast_checked.wait(), timeout=5)
            slow_still_running = 1 in scheduler.in_flight()
            slow_released = release_slow.is_set()
        finally:
            release_slow.set()
            await scheduler.stop()
        return fast_checked.is_set(), slow_still_running, slow_released

    fast_done, slow_running, slow_released = asyncio.run(scenario())
    assert fast_done is True
    assert slow_running is True
    assert slow_released is False
