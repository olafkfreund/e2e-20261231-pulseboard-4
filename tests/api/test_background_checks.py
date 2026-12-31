import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# AC#4: first check within 2 seconds after added, then every interval_seconds.
# A newly added monitor is checked in the background within 2 seconds, then
# repeats every interval_seconds, and last_checked_at is set.

import json
import time
import urllib.error
import urllib.request
import uuid


def _call(method, path, body=None):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, (json.loads(raw) if raw else None)


@pytest.fixture
def monitor():
    base_url = os.environ["TFACTORY_TARGET_URL"]
    status, created = _call(
        "POST",
        "/api/monitors",
        {
            "name": f"bg-{uuid.uuid4().hex}",
            "url": f"{base_url}/health",
            "interval_seconds": 1,
        },
    )
    assert status == 201
    started = time.monotonic()
    yield created, started
    _call("DELETE", f"/api/monitors/{created['id']}")


def _wait_for_checks(monitor_id, count, deadline_seconds):
    deadline = time.monotonic() + deadline_seconds
    checks = []
    while time.monotonic() < deadline:
        status, checks = _call("GET", f"/api/monitors/{monitor_id}/checks")
        assert status == 200
        if len(checks) >= count:
            return checks
        time.sleep(0.1)
    return checks


def test_new_monitor_first_check_within_2_seconds(monitor):
    created, started = monitor
    assert created["last_checked_at"] is None
    checks = _wait_for_checks(created["id"], 1, 2.0)
    assert len(checks) >= 1
    assert time.monotonic() - started <= 2.5


def test_new_monitor_sets_last_checked_at_within_2_seconds(monitor):
    created, _ = monitor
    _wait_for_checks(created["id"], 1, 2.0)
    status, fetched = _call("GET", f"/api/monitors/{created['id']}")
    assert status == 200
    assert fetched["last_checked_at"] is not None


def test_new_monitor_checks_repeat_every_interval_seconds(monitor):
    created, _ = monitor
    checks = _wait_for_checks(created["id"], 2, 5.0)
    assert len(checks) >= 2
