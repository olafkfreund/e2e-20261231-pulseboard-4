# Criterion (AC#9): a paused monitor is not checked; after resuming, the next
# check happens within 2 seconds (Scheduler.schedule_now makes the monitor due
# immediately, even when its interval is 60 seconds).
import asyncio

import pytest

from pulseboard.checker import ProbeResult
from pulseboard.db import Database
from pulseboard.scheduler import Scheduler


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "pulse.db")
    yield database
    database.close()


@pytest.fixture
def probed():
    return []


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def scheduler(db, probed, clock):
    async def fake_probe(url, timeout, client):
        probed.append(url)
        return ProbeResult(
            at="2026-01-01T00:00:00Z",
            ok=True,
            status_code=200,
            duration_ms=5,
            error=None,
        )

    return Scheduler(db, tick_seconds=0.5, probe_func=fake_probe, clock=clock)


async def _tick_and_settle(sched):
    await sched._tick()
    for _ in range(5):
        await asyncio.sleep(0)
    await asyncio.gather(*list(sched._in_flight.values()), return_exceptions=True)


def test_paused_monitor_is_not_checked(db, scheduler, probed):
    mon = db.create_monitor("paused-one", "http://example.invalid/a", 60, 5)
    db.set_paused(mon["id"], True)

    asyncio.run(_tick_and_settle(scheduler))

    assert probed == []


def test_resumed_monitor_is_checked_within_2_seconds(db, scheduler, probed, clock):
    mon = db.create_monitor("resumed-one", "http://example.invalid/b", 60, 5)

    async def scenario():
        # First check runs; next one would not be due for 60 seconds.
        await _tick_and_settle(scheduler)
        assert probed == ["http://example.invalid/b"]
        db.set_paused(mon["id"], True)
        await _tick_and_settle(scheduler)
        assert probed == ["http://example.invalid/b"]
        clock.now += 1
        db.set_paused(mon["id"], False)
        scheduler.schedule_now(mon["id"])
        await _tick_and_settle(scheduler)

    asyncio.run(scenario())

    assert probed == ["http://example.invalid/b", "http://example.invalid/b"]


def test_schedule_now_clears_pending_due_time(db, scheduler, clock):
    mon = db.create_monitor("due-one", "http://example.invalid/c", 60, 5)

    async def scenario():
        await _tick_and_settle(scheduler)
        assert mon["id"] in scheduler._next_due
        scheduler.schedule_now(mon["id"])

    asyncio.run(scenario())

    assert mon["id"] not in scheduler._next_due
