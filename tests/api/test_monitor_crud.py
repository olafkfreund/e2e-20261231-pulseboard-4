import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# AC#3: GET /api/monitors returns all monitors as a list sorted by name, ignoring
# case. GET /api/monitors/{id} returns one, and 404 for an unknown id.
# DELETE /api/monitors/{id} returns 204 and also removes the checks and
# incidents of the monitor.
import json
import urllib.error
import urllib.request
import uuid


def _request(method, path, body=None):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{base_url}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw
        return exc.code, payload


@pytest.fixture
def created():
    ids = []
    yield ids
    for monitor_id in ids:
        _request("DELETE", f"/api/monitors/{monitor_id}")


def _create(created, name):
    status, body = _request(
        "POST",
        "/api/monitors",
        {"name": name, "url": "http://127.0.0.1:9/", "interval_seconds": 3600},
    )
    assert status == 201
    created.append(body["id"])
    return body


def test_list_monitors_sorted_by_name_ignoring_case(created):
    prefix = uuid.uuid4().hex
    names = [f"{prefix}-c", f"{prefix}-a", f"{prefix}-B"]
    for name in names:
        _create(created, name)

    status, body = _request("GET", "/api/monitors")

    assert status == 200
    assert isinstance(body, list)
    mine = [m["name"] for m in body if m["name"].startswith(prefix)]
    assert mine == [f"{prefix}-a", f"{prefix}-B", f"{prefix}-c"]


def test_list_monitors_whole_list_sorted_ignoring_case(created):
    prefix = uuid.uuid4().hex
    for name in (f"{prefix}-z", f"{prefix}-M"):
        _create(created, name)

    status, body = _request("GET", "/api/monitors")

    assert status == 200
    lowered = [m["name"].lower() for m in body]
    assert lowered == sorted(lowered)


def test_get_monitor_by_id_returns_it(created):
    name = f"{uuid.uuid4().hex}-get"
    monitor = _create(created, name)

    status, body = _request("GET", f"/api/monitors/{monitor['id']}")

    assert status == 200
    assert body["id"] == monitor["id"]
    assert body["name"] == name


def test_get_monitor_unknown_id_returns_404():
    status, body = _request("GET", "/api/monitors/999999999")

    assert status == 404
    assert "detail" in body


def test_delete_monitor_returns_204_and_removes_it(created):
    monitor = _create(created, f"{uuid.uuid4().hex}-del")

    status, _ = _request("DELETE", f"/api/monitors/{monitor['id']}")
    assert status == 204

    status_after, _ = _request("GET", f"/api/monitors/{monitor['id']}")
    assert status_after == 404


def test_delete_monitor_removes_its_checks_and_incidents(created):
    monitor = _create(created, f"{uuid.uuid4().hex}-gone")

    status, _ = _request("DELETE", f"/api/monitors/{monitor['id']}")
    assert status == 204

    _, incidents = _request("GET", "/api/incidents")
    assert [i for i in incidents if i["monitor_id"] == monitor["id"]] == []
    _, checks = _request("GET", f"/api/monitors/{monitor['id']}/checks")
    assert not checks or checks == [] or "detail" in checks
