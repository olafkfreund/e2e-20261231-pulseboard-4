import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# AC#9: POST /api/monitors/{id}/pause and POST /api/monitors/{id}/resume return 200 with
# the monitor. A paused monitor is not checked. After resuming, the next check comes
# within 2 seconds.
import json
import time
import urllib.error
import urllib.request
import uuid


def _base():
    return os.environ["TFACTORY_TARGET_URL"]


def _request(method, path, body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_base() + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except ValueError:
            return exc.code, raw


@pytest.fixture
def monitor():
    name = f"pr-{uuid.uuid4().hex}"
    status, mon = _request(
        "POST",
        "/api/monitors",
        {"name": name, "url": _base() + "/health", "interval_seconds": 1, "timeout_seconds": 5},
    )
    assert status == 201
    yield mon
    _request("DELETE", f"/api/monitors/{mon['id']}")


def _checks(mid):
    status, body = _request("GET", f"/api/monitors/{mid}/checks?limit=100")
    assert status == 200
    return body


def test_pause_existing_monitor_returns_200_with_paused_monitor(monitor):
    status, body = _request("POST", f"/api/monitors/{monitor['id']}/pause")
    assert status == 200
    assert body["id"] == monitor["id"]
    assert body["name"] == monitor["name"]
    assert body["paused"] is True


def test_resume_paused_monitor_returns_200_with_unpaused_monitor(monitor):
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    status, body = _request("POST", f"/api/monitors/{monitor['id']}/resume")
    assert status == 200
    assert body["id"] == monitor["id"]
    assert body["paused"] is False


def test_pause_unknown_monitor_returns_404():
    status, body = _request("POST", "/api/monitors/999999999/pause")
    assert status == 404
    assert "detail" in body


def test_resume_unknown_monitor_returns_404():
    status, body = _request("POST", "/api/monitors/999999999/resume")
    assert status == 404
    assert "detail" in body


def test_paused_monitor_is_not_checked(monitor):
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    time.sleep(0.5)  # let any in-flight check finish
    before = len(_checks(monitor["id"]))
    time.sleep(3.5)  # interval is 1 second: several checks would occur if not paused
    after = len(_checks(monitor["id"]))
    assert after == before


def test_resumed_monitor_is_checked_within_2_seconds(monitor):
    _request("POST", f"/api/monitors/{monitor['id']}/pause")
    time.sleep(0.5)
    before = len(_checks(monitor["id"]))
    time.sleep(1.5)
    status, _ = _request("POST", f"/api/monitors/{monitor['id']}/resume")
    assert status == 200
    deadline = time.monotonic() + 2.0
    after = before
    while time.monotonic() < deadline:
        after = len(_checks(monitor["id"]))
        if after > before:
            break
        time.sleep(0.1)
    assert after > before
