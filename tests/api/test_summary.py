import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#10): summary counts; paused counts only as paused.
# GET /api/summary returns {"total": int, "up": int, "down": int, "unknown": int,
# "paused": int}. A paused monitor counts only as `paused`, so the last four
# numbers add up to `total`.
import json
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
        try:
            return exc.code, (json.loads(raw) if raw else None)
        except ValueError:
            return exc.code, raw


@pytest.fixture
def created_ids():
    ids = []
    yield ids
    for monitor_id in ids:
        _call("DELETE", f"/api/monitors/{monitor_id}")


def _create(created_ids):
    status, mon = _call(
        "POST",
        "/api/monitors",
        {
            "name": f"summary-{uuid.uuid4().hex}",
            "url": "http://127.0.0.1:1/",
            "interval_seconds": 3600,
        },
    )
    assert status == 201
    created_ids.append(mon["id"])
    return mon


def test_summary_has_required_integer_keys():
    status, body = _call("GET", "/api/summary")
    assert status == 200
    for key in ("total", "up", "down", "unknown", "paused"):
        assert isinstance(body[key], int)


def test_summary_states_and_paused_add_up_to_total():
    status, body = _call("GET", "/api/summary")
    assert status == 200
    assert body["up"] + body["down"] + body["unknown"] + body["paused"] == body["total"]


def test_summary_paused_monitor_counts_only_as_paused(created_ids):
    _, before = _call("GET", "/api/summary")
    mon = _create(created_ids)
    status, paused = _call("POST", f"/api/monitors/{mon['id']}/pause")
    assert status == 200
    assert paused["paused"] is True

    status, after = _call("GET", "/api/summary")
    assert status == 200
    assert after["total"] == before["total"] + 1
    assert after["paused"] == before["paused"] + 1
    assert after["up"] == before["up"]
    assert after["down"] == before["down"]
    assert after["unknown"] == before["unknown"]
    assert after["up"] + after["down"] + after["unknown"] + after["paused"] == after["total"]


def test_summary_resumed_monitor_no_longer_counts_as_paused(created_ids):
    mon = _create(created_ids)
    _call("POST", f"/api/monitors/{mon['id']}/pause")
    _, paused_summary = _call("GET", "/api/summary")
    status, _ = _call("POST", f"/api/monitors/{mon['id']}/resume")
    assert status == 200

    _, resumed_summary = _call("GET", "/api/summary")
    assert resumed_summary["paused"] == paused_summary["paused"] - 1
    assert resumed_summary["total"] == paused_summary["total"]
    assert (
        resumed_summary["up"]
        + resumed_summary["down"]
        + resumed_summary["unknown"]
        + resumed_summary["paused"]
        == resumed_summary["total"]
    )
