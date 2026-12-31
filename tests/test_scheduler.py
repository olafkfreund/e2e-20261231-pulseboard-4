"""Tests for the background scheduler."""

from __future__ import annotations

import asyncio
import time

import pytest

from pulseboard.checker import ProbeResult
from pulseboard.db import STATE_DOWN, STATE_UP, Database
from pulseboard.scheduler import Scheduler
from pulseboard.timeutil import utcnow_str


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "pulse.db")
    try:
        yield database
    finally:
        database.close()


async def wait_until(predicate, timeout: float = 5.0, step: float = 0.05) -> float:
    """Wait until ``predicate()`` is true; return the elapsed seconds."""
    start = time.perf_counter()
    while not predicate():
        if time.perf_counter() - start > timeout:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(step)
    return time.perf_counter() - start


def n_checks(db: Database, monitor_id: int) -> int:
    return len(db.list_checks(monitor_id, limit=100))


def test_first_check_within_two_seconds(db, target_server):
    async def main():
        async with Scheduler(db) as sched:
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=60)
            elapsed = await wait_until(lambda: n_checks(db, mon["id"]) >= 1, timeout=3)
            assert elapsed < 2
            assert sched.running

    run(main())
    mon = db.list_monitors()[0]
    assert mon["state"] == STATE_UP
    assert mon["last_checked_at"] is not None
    assert target_server.methods[0] == "GET"


def test_schedule_now_checks_immediately(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=30) as sched:
            await asyncio.sleep(0.1)  # first (empty) round done; next round in 30 s
            mon = db.create_monitor("A", target_server.url("/a"))
            sched.schedule_now(mon["id"])
            elapsed = await wait_until(lambda: n_checks(db, mon["id"]) >= 1, timeout=3)
            assert elapsed < 1

    run(main())


def test_checks_repeat_every_interval(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05):
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=1)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 1)
            t0 = time.perf_counter()
            await wait_until(lambda: n_checks(db, mon["id"]) >= 3, timeout=5)
            elapsed = time.perf_counter() - t0
            # two further checks, one interval apart each
            assert 1.7 <= elapsed <= 3.0
            return mon["id"]

    monitor_id = run(main())
    assert target_server.hits["/a"] == n_checks(db, monitor_id)


def test_not_checked_before_interval(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05):
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=60)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 1)
            await asyncio.sleep(1.0)
            assert n_checks(db, mon["id"]) == 1

    run(main())


def test_slow_target_does_not_delay_others(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05):
            slow = db.create_monitor(
                "Slow", target_server.url("/slow/3"), interval_seconds=1, timeout_seconds=10
            )
            fast = db.create_monitor("Fast", target_server.url("/fast"), interval_seconds=1)
            await wait_until(lambda: n_checks(db, fast["id"]) >= 3, timeout=3.5)
            # the slow check has not finished yet, and never overlaps with itself
            assert n_checks(db, slow["id"]) == 0
            assert target_server.hits["/slow/3"] == 1

    run(main())


def test_paused_monitor_not_checked_and_resume_within_two_seconds(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.2) as sched:
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=60)
            db.set_paused(mon["id"], True)
            sched.cancel(mon["id"])
            await asyncio.sleep(1.0)
            assert n_checks(db, mon["id"]) == 0

            db.set_paused(mon["id"], False)
            elapsed = await wait_until(lambda: n_checks(db, mon["id"]) >= 1, timeout=3)
            assert elapsed < 2

    run(main())


def test_resume_without_notification_is_due_at_once(db, target_server):
    """Even if the API forgets to notify, a resumed monitor is checked soon."""

    async def main():
        async with Scheduler(db, tick_seconds=0.1):
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=60)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 1)
            db.set_paused(mon["id"], True)
            await asyncio.sleep(0.4)
            db.set_paused(mon["id"], False)
            elapsed = await wait_until(lambda: n_checks(db, mon["id"]) >= 2, timeout=3)
            assert elapsed < 2

    run(main())


def test_quick_pause_resume_with_schedule_now(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.5) as sched:
            mon = db.create_monitor("A", target_server.url("/a"), interval_seconds=60)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 1)
            db.set_paused(mon["id"], True)
            sched.cancel(mon["id"])
            db.set_paused(mon["id"], False)
            sched.schedule_now(mon["id"])
            elapsed = await wait_until(lambda: n_checks(db, mon["id"]) >= 2, timeout=3)
            assert elapsed < 2

    run(main())


def test_cancel_stops_check_in_flight(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05) as sched:
            mon = db.create_monitor(
                "Slow", target_server.url("/slow/2"), interval_seconds=60, timeout_seconds=10
            )
            await wait_until(lambda: mon["id"] in sched.in_flight())
            db.set_paused(mon["id"], True)
            sched.cancel(mon["id"])
            assert mon["id"] not in sched.in_flight()
            await asyncio.sleep(2.5)
            assert n_checks(db, mon["id"]) == 0

    run(main())


def test_deleted_monitor_is_forgotten(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05) as sched:
            mon = db.create_monitor(
                "Slow", target_server.url("/slow/1"), interval_seconds=60, timeout_seconds=10
            )
            await wait_until(lambda: mon["id"] in sched.in_flight())
            db.delete_monitor(mon["id"])
            await wait_until(lambda: not sched.in_flight(), timeout=1)

    run(main())
    assert db.list_monitors() == []


def test_two_failures_set_down_and_open_incident(db, target_server):
    async def main():
        async with Scheduler(db, tick_seconds=0.05):
            mon = db.create_monitor("A", target_server.url("/status/500"), interval_seconds=1)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 2, timeout=4)
            return mon["id"]

    monitor_id = run(main())
    assert db.get_monitor(monitor_id)["state"] == STATE_DOWN
    incidents = db.list_incidents(open_only=True)
    assert len(incidents) == 1
    first_failed = db.list_checks(monitor_id, limit=100)[-1]
    assert incidents[0]["started_at"] == first_failed["at"]


def test_checks_continue_after_restart(tmp_path, target_server):
    path = tmp_path / "pulse.db"

    async def first_run(db):
        async with Scheduler(db, tick_seconds=0.05):
            mon = db.create_monitor("A", target_server.url("/status/503"), interval_seconds=1)
            await wait_until(lambda: len(db.list_incidents(open_only=True)) == 1, timeout=4)
            return mon["id"]

    with Database(path) as db:
        monitor_id = run(first_run(db))
        before = n_checks(db, monitor_id)

    async def second_run(db):
        async with Scheduler(db, tick_seconds=0.05):
            elapsed = await wait_until(lambda: n_checks(db, monitor_id) > before, timeout=3)
            assert elapsed < 2
            await wait_until(lambda: n_checks(db, monitor_id) > before + 1, timeout=3)

    with Database(path) as db:
        run(second_run(db))
        assert db.get_monitor(monitor_id)["state"] == STATE_DOWN
        # the open incident stayed open and no second one opened
        assert len(db.list_incidents()) == 1
        assert len(db.list_incidents(open_only=True)) == 1


def test_probe_errors_do_not_stop_scheduler(db):
    calls: list[str] = []

    async def flaky_probe(url, timeout, client=None):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return ProbeResult(at=utcnow_str(), ok=True, status_code=200, duration_ms=1, error=None)

    async def main():
        async with Scheduler(db, tick_seconds=0.05, probe_func=flaky_probe):
            mon = db.create_monitor("A", "http://example.invalid/", interval_seconds=1)
            await wait_until(lambda: n_checks(db, mon["id"]) >= 1, timeout=4)

    run(main())
    assert len(calls) >= 2


def test_stop_cancels_in_flight_and_is_idempotent(db, target_server):
    async def main():
        sched = Scheduler(db, tick_seconds=0.05)
        await sched.start()
        await sched.start()  # no second loop
        mon = db.create_monitor(
            "Slow", target_server.url("/slow/3"), interval_seconds=60, timeout_seconds=10
        )
        await wait_until(lambda: mon["id"] in sched.in_flight())
        t0 = time.perf_counter()
        await sched.stop()
        assert time.perf_counter() - t0 < 1
        assert not sched.running
        assert sched.in_flight() == set()
        await sched.stop()
        return mon["id"]

    monitor_id = run(main())
    assert n_checks(db, monitor_id) == 0
