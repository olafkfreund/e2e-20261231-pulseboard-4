"""Tests for the HTTP API."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from pulseboard.app import create_app
from pulseboard.timeutil import parse_ts


def add(client, name="Site", url="http://127.0.0.1:9/", **extra):
    resp = client.post("/api/monitors", json={"name": name, "url": url, **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()


def wait_until(predicate, timeout: float = 5.0, step: float = 0.05) -> float:
    start = time.perf_counter()
    while not predicate():
        if time.perf_counter() - start > timeout:
            raise AssertionError("condition not met in time")
        time.sleep(step)
    return time.perf_counter() - start


def db_of(client):
    return client.app.state.db


# -- health ------------------------------------------------------------------------


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# -- create ------------------------------------------------------------------------


def test_create_monitor_defaults(client):
    resp = client.post("/api/monitors", json={"name": "Shop", "url": "https://example.com/"})
    assert resp.status_code == 201
    assert resp.json() == {
        "id": resp.json()["id"],
        "name": "Shop",
        "url": "https://example.com/",
        "interval_seconds": 60,
        "timeout_seconds": 5,
        "paused": False,
        "state": "unknown",
        "last_checked_at": None,
    }
    assert isinstance(resp.json()["id"], int)


def test_create_monitor_custom_values_and_trimmed_name(client):
    mon = add(client, name="  API  ", url="http://10.0.0.5:8080/x", interval_seconds=3600,
              timeout_seconds=30)
    assert mon["name"] == "API"
    assert mon["interval_seconds"] == 3600
    assert mon["timeout_seconds"] == 30


@pytest.mark.parametrize("name", ["shop", "SHOP", "  Shop ", "sHoP"])
def test_duplicate_name_conflict(client, name):
    add(client, name="Shop")
    resp = client.post("/api/monitors", json={"name": name, "url": "http://a.example/"})
    assert resp.status_code == 409
    assert "detail" in resp.json()
    assert len(client.get("/api/monitors").json()) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "url": "http://a.example/"},
        {"name": "   ", "url": "http://a.example/"},
        {"url": "http://a.example/"},
        {"name": "A"},
        {"name": "A", "url": "ftp://a.example/"},
        {"name": "A", "url": "/relative/path"},
        {"name": "A", "url": "example.com"},
        {"name": "A", "url": "http://"},
        {"name": "A", "url": "http://a.example/", "interval_seconds": 0},
        {"name": "A", "url": "http://a.example/", "interval_seconds": 3601},
        {"name": "A", "url": "http://a.example/", "timeout_seconds": 0},
        {"name": "A", "url": "http://a.example/", "timeout_seconds": 31},
        {"name": "A", "url": "http://a.example/", "interval_seconds": "abc"},
    ],
)
def test_create_invalid_returns_422(client, payload):
    resp = client.post("/api/monitors", json=payload)
    assert resp.status_code == 422
    assert "detail" in resp.json()
    assert client.get("/api/monitors").json() == []


def test_create_with_invalid_json_returns_422(client):
    resp = client.post(
        "/api/monitors", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert "detail" in resp.json()


# -- list, get, delete ---------------------------------------------------------------


def test_list_sorted_by_name_ignoring_case(client):
    for name in ["beta", "Alpha", "gamma", "Delta"]:
        add(client, name=name)
    names = [m["name"] for m in client.get("/api/monitors").json()]
    assert names == ["Alpha", "beta", "Delta", "gamma"]


def test_get_monitor_and_unknown(client):
    mon = add(client)
    resp = client.get(f"/api/monitors/{mon['id']}")
    assert resp.status_code == 200
    assert resp.json() == mon
    for bad in [9999, 0, -1, 2**70]:
        resp = client.get(f"/api/monitors/{bad}")
        assert resp.status_code == 404
        assert "detail" in resp.json()


def test_non_integer_id_returns_422(client):
    resp = client.get("/api/monitors/abc")
    assert resp.status_code == 422
    assert "detail" in resp.json()


def test_delete_monitor_removes_checks_and_incidents(client):
    mon = add(client)
    other = add(client, name="Other")
    db = db_of(client)
    for _ in range(3):
        db.record_check(mon["id"], False, None, 10, "Connection failed")
    db.record_check(other["id"], True, 200, 10, None)
    assert len(client.get("/api/incidents").json()) == 1

    resp = client.delete(f"/api/monitors/{mon['id']}")
    assert resp.status_code == 204
    assert resp.content == b""
    assert client.get(f"/api/monitors/{mon['id']}").status_code == 404
    assert client.get(f"/api/monitors/{mon['id']}/checks").status_code == 404
    assert db.list_checks(mon["id"]) == []
    assert client.get("/api/incidents").json() == []
    assert [m["id"] for m in client.get("/api/monitors").json()] == [other["id"]]
    assert len(db.list_checks(other["id"])) == 1


def test_delete_unknown_returns_404(client):
    resp = client.delete("/api/monitors/123")
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_name_can_be_reused_after_delete(client):
    mon = add(client, name="Shop")
    client.delete(f"/api/monitors/{mon['id']}")
    add(client, name="shop")


# -- checks --------------------------------------------------------------------------


def test_checks_newest_first_with_limit(client):
    mon = add(client)
    db = db_of(client)
    for i in range(60):
        db.record_check(mon["id"], True, 200, i, None, f"2027-03-01T09:{i // 60:02d}:{i % 60:02d}Z")

    resp = client.get(f"/api/monitors/{mon['id']}/checks")
    assert resp.status_code == 200
    checks = resp.json()
    assert len(checks) == 50
    assert [c["duration_ms"] for c in checks] == list(range(59, 9, -1))
    assert set(checks[0]) == {"id", "monitor_id", "at", "ok", "status_code", "duration_ms",
                              "error"}

    checks = client.get(f"/api/monitors/{mon['id']}/checks", params={"limit": 3}).json()
    assert [c["duration_ms"] for c in checks] == [59, 58, 57]
    assert len(client.get(f"/api/monitors/{mon['id']}/checks?limit=100").json()) == 60
    assert len(client.get(f"/api/monitors/{mon['id']}/checks?limit=1").json()) == 1


@pytest.mark.parametrize("limit", ["0", "101", "-1", "x"])
def test_checks_invalid_limit(client, limit):
    mon = add(client)
    resp = client.get(f"/api/monitors/{mon['id']}/checks", params={"limit": limit})
    assert resp.status_code == 422
    assert "detail" in resp.json()


def test_checks_unknown_monitor(client):
    resp = client.get("/api/monitors/77/checks")
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_failed_check_fields(client):
    mon = add(client)
    db_of(client).record_check(mon["id"], False, None, 5000, "Timeout: no response within 5 s")
    check = client.get(f"/api/monitors/{mon['id']}/checks").json()[0]
    assert check["ok"] is False
    assert check["status_code"] is None
    assert check["error"] == "Timeout: no response within 5 s"
    parse_ts(check["at"])
    assert client.get(f"/api/monitors/{mon['id']}").json()["last_checked_at"] == check["at"]


# -- incidents -----------------------------------------------------------------------


def test_incidents_newest_first_and_open_filter(client):
    a = add(client, name="A")
    b = add(client, name="B")
    db = db_of(client)
    db.record_check(a["id"], False, 500, 1, "Unexpected status 500", "2027-03-01T09:00:00Z")
    db.record_check(a["id"], False, 500, 1, "Unexpected status 500", "2027-03-01T09:01:00Z")
    db.record_check(a["id"], True, 200, 1, None, "2027-03-01T09:02:00Z")
    db.record_check(b["id"], False, None, 1, "Connection failed", "2027-03-01T10:00:00Z")
    db.record_check(b["id"], False, None, 1, "Connection failed", "2027-03-01T10:01:00Z")
    db.record_check(b["id"], False, None, 1, "Connection failed", "2027-03-01T10:02:00Z")

    incidents = client.get("/api/incidents").json()
    assert [(i["monitor_id"], i["started_at"], i["ended_at"]) for i in incidents] == [
        (b["id"], "2027-03-01T10:00:00Z", None),
        (a["id"], "2027-03-01T09:00:00Z", "2027-03-01T09:02:00Z"),
    ]
    open_incidents = client.get("/api/incidents", params={"open": "true"}).json()
    assert [i["monitor_id"] for i in open_incidents] == [b["id"]]
    assert len(client.get("/api/incidents?open=false").json()) == 2

    assert client.get(f"/api/monitors/{a['id']}").json()["state"] == "up"
    assert client.get(f"/api/monitors/{b['id']}").json()["state"] == "down"


def test_incidents_invalid_open_value(client):
    resp = client.get("/api/incidents", params={"open": "maybe"})
    assert resp.status_code == 422
    assert "detail" in resp.json()


# -- pause / resume / summary --------------------------------------------------------


def test_pause_and_resume(client):
    mon = add(client)
    resp = client.post(f"/api/monitors/{mon['id']}/pause")
    assert resp.status_code == 200
    assert resp.json()["paused"] is True
    assert client.get(f"/api/monitors/{mon['id']}").json()["paused"] is True

    resp = client.post(f"/api/monitors/{mon['id']}/resume")
    assert resp.status_code == 200
    assert resp.json()["paused"] is False


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_pause_resume_unknown(client, action):
    resp = client.post(f"/api/monitors/404/{action}")
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_summary(client):
    assert client.get("/api/summary").json() == {
        "total": 0, "up": 0, "down": 0, "unknown": 0, "paused": 0
    }
    db = db_of(client)
    up = add(client, name="up")
    down = add(client, name="down")
    add(client, name="unknown")
    paused_up = add(client, name="paused")
    db.record_check(up["id"], True, 200, 1, None)
    db.record_check(down["id"], False, 500, 1, "x")
    db.record_check(down["id"], False, 500, 1, "x")
    db.record_check(paused_up["id"], True, 200, 1, None)
    client.post(f"/api/monitors/{paused_up['id']}/pause")

    summary = client.get("/api/summary").json()
    assert summary == {"total": 4, "up": 1, "down": 1, "unknown": 1, "paused": 1}
    assert summary["up"] + summary["down"] + summary["unknown"] + summary["paused"] == 4


# -- errors are JSON -------------------------------------------------------------------


def test_unknown_route_and_method_return_json(client):
    resp = client.get("/api/nope")
    assert resp.status_code == 404
    assert "detail" in resp.json()
    resp = client.put("/api/monitors")
    assert resp.status_code == 405
    assert "detail" in resp.json()
    resp = client.get("/static/does-not-exist.js")
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_unexpected_error_returns_json_500(client, monkeypatch):
    def boom():
        raise RuntimeError("database exploded")

    monkeypatch.setattr(db_of(client), "summary", boom)
    resp = client.get("/api/summary")
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error"}


# -- with the scheduler --------------------------------------------------------------


def test_new_monitor_checked_within_two_seconds(make_client, target_server):
    client = make_client()
    mon = add(client, url=target_server.url("/ok"))
    elapsed = wait_until(
        lambda: client.get(f"/api/monitors/{mon['id']}").json()["state"] == "up", timeout=3
    )
    assert elapsed < 2
    checks = client.get(f"/api/monitors/{mon['id']}/checks").json()
    assert checks[0]["ok"] is True
    assert checks[0]["status_code"] == 200


def test_paused_monitor_not_checked_and_resume_checks_soon(make_client, target_server):
    client = make_client(tick_seconds=0.1)
    mon = add(client, url=target_server.url("/p"), interval_seconds=1)
    mid = mon["id"]
    wait_until(lambda: target_server.hits["/p"] >= 1, timeout=3)

    client.post(f"/api/monitors/{mid}/pause")
    time.sleep(0.3)  # let a check that was already started finish
    hits = target_server.hits["/p"]
    n_checks = len(client.get(f"/api/monitors/{mid}/checks").json())
    time.sleep(1.5)
    assert target_server.hits["/p"] == hits
    assert len(client.get(f"/api/monitors/{mid}/checks").json()) == n_checks

    client.post(f"/api/monitors/{mid}/resume")
    elapsed = wait_until(lambda: target_server.hits["/p"] > hits, timeout=3)
    assert elapsed < 2


def test_failing_monitor_goes_down_with_one_incident(make_client, target_server):
    client = make_client(tick_seconds=0.05)
    mon = add(client, url=target_server.url("/status/503"), interval_seconds=1)
    wait_until(
        lambda: client.get(f"/api/monitors/{mon['id']}").json()["state"] == "down", timeout=5
    )
    incidents = client.get("/api/incidents?open=true").json()
    assert len(incidents) == 1
    checks = client.get(f"/api/monitors/{mon['id']}/checks").json()
    assert incidents[0]["started_at"] == checks[-1]["at"]
    assert checks[0]["error"] == "Unexpected status 503"


def test_data_survives_restart(tmp_path, make_client):
    path = tmp_path / "keep.db"
    with TestClient(create_app(path, run_scheduler=False)) as first:
        mon = add(first, name="Keep")
        db = db_of(first)
        db.record_check(mon["id"], False, None, 1, "down", "2027-03-01T09:00:00Z")
        db.record_check(mon["id"], False, None, 1, "down", "2027-03-01T09:01:00Z")

    second = make_client(db_path=path, run_scheduler=False)
    assert client_monitor_names(second) == ["Keep"]
    assert len(second.get(f"/api/monitors/{mon['id']}/checks").json()) == 2
    assert len(second.get("/api/incidents?open=true").json()) == 1


def client_monitor_names(client):
    return [m["name"] for m in client.get("/api/monitors").json()]


def test_database_file_created_on_start(tmp_path, make_client):
    path = tmp_path / "nested" / "new.db"
    assert not path.exists()
    make_client(db_path=path, run_scheduler=False)
    assert path.exists()


def test_app_has_no_state_before_start(tmp_path):
    app = create_app(tmp_path / "x.db")
    assert not (tmp_path / "x.db").exists()
    assert app.title == "Pulseboard"
