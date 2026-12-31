"""Tests for the HTTP probe."""

from __future__ import annotations

import asyncio
import time

import pytest

from pulseboard.checker import ProbeResult, make_client, probe
from pulseboard.timeutil import parse_ts


def run(coro):
    return asyncio.run(coro)


def test_ok_status_200(target_server):
    result = run(probe(target_server.url("/status/200"), 5))
    assert isinstance(result, ProbeResult)
    assert result.ok is True
    assert result.status_code == 200
    assert result.error is None
    assert result.duration_ms >= 0
    parse_ts(result.at)  # well-formed UTC timestamp


def test_one_get_request_per_probe(target_server):
    run(probe(target_server.url("/status/204"), 5))
    assert target_server.methods == ["GET"]
    assert target_server.hits["/status/204"] == 1


@pytest.mark.parametrize("code", [200, 201, 204, 301, 304, 399])
def test_statuses_200_to_399_are_ok(target_server, code):
    result = run(probe(target_server.url(f"/status/{code}"), 5))
    assert result.ok is True
    assert result.status_code == code
    assert result.error is None


@pytest.mark.parametrize("code", [400, 404, 418, 500, 503])
def test_other_statuses_fail_with_error(target_server, code):
    result = run(probe(target_server.url(f"/status/{code}"), 5))
    assert result.ok is False
    assert result.status_code == code
    assert result.error and str(code) in result.error


def test_redirect_not_followed(target_server):
    result = run(probe(target_server.url("/redirect"), 5))
    assert result.ok is True
    assert result.status_code == 302
    assert target_server.hits["/redirect"] == 1
    assert target_server.hits["/status/500"] == 0


def test_timeout_is_failed_check(target_server):
    start = time.perf_counter()
    result = run(probe(target_server.url("/slow/3"), 1))
    elapsed = time.perf_counter() - start
    assert result.ok is False
    assert result.status_code is None
    assert result.error and "timeout" in result.error.lower()
    assert elapsed < 2.5
    assert 900 <= result.duration_ms < 2500


def test_connection_refused_is_failed_check(closed_port_url):
    result = run(probe(closed_port_url, 2))
    assert result.ok is False
    assert result.status_code is None
    assert result.error
    assert result.error.lower().startswith("connection failed")


def test_unresolvable_host_is_failed_check():
    result = run(probe("http://nonexistent.invalid/", 2))
    assert result.ok is False
    assert result.status_code is None
    assert result.error


def test_shared_client_is_not_closed(target_server):
    async def go():
        async with make_client() as client:
            first = await probe(target_server.url("/status/200"), 5, client=client)
            second = await probe(target_server.url("/status/500"), 5, client=client)
            assert not client.is_closed
            return first, second

    first, second = run(go())
    assert first.ok is True
    assert second.ok is False


def test_slow_probe_does_not_block_others(target_server):
    async def go():
        async with make_client() as client:
            slow = asyncio.create_task(probe(target_server.url("/slow/2"), 5, client=client))
            await asyncio.sleep(0.1)
            start = time.perf_counter()
            fast = await probe(target_server.url("/status/200"), 5, client=client)
            fast_elapsed = time.perf_counter() - start
            slow_result = await slow
            return fast, fast_elapsed, slow_result

    fast, fast_elapsed, slow_result = run(go())
    assert fast.ok is True
    assert fast_elapsed < 1.0
    assert slow_result.ok is True


def test_cancellation_propagates(target_server):
    async def go():
        task = asyncio.create_task(probe(target_server.url("/slow/3"), 5))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(go())
