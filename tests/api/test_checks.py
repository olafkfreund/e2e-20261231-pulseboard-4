import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#8): GET /api/monitors/{id}/checks returns the checks of the
# monitor, newest first. The optional `limit` (1 to 100, default 50) keeps the
# newest ones. A limit outside 1-100 returns 422.
import json
import time
import urllib.error
import urllib.request
import uuid


def _base_url():
    return os.environ["TFACTORY_TARGET_URL"]


def _request(method, path, body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        _base_url() + path, data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except ValueError:
            return exc.code, None


def _wait_for_checks(monitor_id, minimum, deadline_seconds):
    deadline = time.monotonic() + deadline_seconds
    checks = []
    while time.monotonic() < deadline:
        status, checks = _request(
            "GET", f"/api/monitors/{monitor_id}/checks?limit=100"
        )
        assert status == 200
        if len(checks) >= minimum:
            return checks
        time.sleep(0.5)
    return checks


@pytest.fixture
def make_monitor():
    created = []

    def _make():
        payload = {
            "name": f"checks-{uuid.uuid4().hex}",
            "url": f"{_base_url()}/health",
            "interval_seconds": 1,
            "timeout_seconds": 5,
        }
        status, monitor = _request("POST", "/api/monitors", payload)
        assert status == 201
        created.append(monitor["id"])
        return monitor

    yield _make
    for monitor_id in created:
        _request("DELETE", f"/api/monitors/{monitor_id}")


def test_checks_newest_first(make_monitor):
    monitor = make_monitor()
    checks = _wait_for_checks(monitor["id"], 3, 30)
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    status, checks = _request("GET", f"/api/monitors/{monitor['id']}/checks")
    assert status == 200
    assert len(checks) >= 3
    ids = [c["id"] for c in checks]
    assert ids == sorted(ids, reverse=True)
    times = [c["at"] for c in checks]
    assert times == sorted(times, reverse=True)


def test_checks_limit_keeps_newest(make_monitor):
    monitor = make_monitor()
    _wait_for_checks(monitor["id"], 3, 30)
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    _, full = _request("GET", f"/api/monitors/{monitor['id']}/checks")
    status, limited = _request(
        "GET", f"/api/monitors/{monitor['id']}/checks?limit=2"
    )
    assert status == 200
    assert len(limited) == 2
    assert [c["id"] for c in limited] == [c["id"] for c in full[:2]]


def test_checks_limit_1_returns_single_newest(make_monitor):
    monitor = make_monitor()
    _wait_for_checks(monitor["id"], 2, 30)
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    _, full = _request("GET", f"/api/monitors/{monitor['id']}/checks")
    status, limited = _request(
        "GET", f"/api/monitors/{monitor['id']}/checks?limit=1"
    )
    assert status == 200
    assert len(limited) == 1
    assert limited[0]["id"] == full[0]["id"]


def test_checks_limit_100_is_accepted(make_monitor):
    monitor = make_monitor()
    status, checks = _request(
        "GET", f"/api/monitors/{monitor['id']}/checks?limit=100"
    )
    assert status == 200
    assert len(checks) <= 100


@pytest.mark.slow
def test_checks_default_limit_is_50(make_monitor):
    monitor = make_monitor()
    checks = _wait_for_checks(monitor["id"], 51, 120)
    assert len(checks) >= 51
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    status, default = _request("GET", f"/api/monitors/{monitor['id']}/checks")
    assert status == 200
    assert len(default) == 50


@pytest.mark.parametrize(
    "limit",
    ["0", "101", "-1", "1000", "abc"],
    ids=["zero", "101", "negative", "1000", "non-numeric"],
)
def test_checks_limit_out_of_range_returns_422(make_monitor, limit):
    monitor = make_monitor()
    status, body = _request(
        "GET", f"/api/monitors/{monitor['id']}/checks?limit={limit}"
    )
    assert status == 422
    assert "detail" in body
