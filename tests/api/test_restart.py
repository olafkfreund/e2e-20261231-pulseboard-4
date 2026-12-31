import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#11): Monitors, checks and incidents are still there after the
# service is stopped and started again with the same database file, and the
# checks go on by themselves. An incident that was open stays open until the
# next ok check, and no second one opens.
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None)


def _wait_until(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.2)
    return predicate()


class _Instance:
    def __init__(self, db_path):
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [
                sys.executable, "-m", "pulseboard",
                "--host", "127.0.0.1",
                "--port", str(self.port),
                "--db", str(db_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def wait_ready(self):
        def ready():
            try:
                return _call("GET", f"{self.base}/health")[0] == 200
            except (urllib.error.URLError, ConnectionError, OSError):
                return False

        assert _wait_until(ready, 20), "service did not start"

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "restart.db"


def test_restart_same_db_keeps_data_and_checks_continue(db_path):
    target = os.environ["TFACTORY_TARGET_URL"]
    name = f"restart-{uuid.uuid4().hex}"
    first = _Instance(db_path)
    second = None
    try:
        first.wait_ready()
        status, mon = _call(
            "POST",
            f"{first.base}/api/monitors",
            {"name": name, "url": f"{target}/health", "interval_seconds": 1},
        )
        assert status == 201
        mid = mon["id"]

        def has_checks():
            s, checks = _call("GET", f"{first.base}/api/monitors/{mid}/checks")
            return checks if s == 200 and len(checks) >= 1 else None

        before = _wait_until(has_checks, 10)
        assert before, "no check ran before restart"
        count_before = len(before)
        first.stop()

        second = _Instance(db_path)
        second.wait_ready()

        status, got = _call("GET", f"{second.base}/api/monitors/{mid}")
        assert status == 200
        assert got["name"] == name

        status, kept = _call("GET", f"{second.base}/api/monitors/{mid}/checks?limit=100")
        assert status == 200
        assert len(kept) >= count_before

        # No request is made to trigger checks: they must go on by themselves.
        def more_checks():
            s, checks = _call(
                "GET", f"{second.base}/api/monitors/{mid}/checks?limit=100"
            )
            return s == 200 and len(checks) > len(kept)

        assert _wait_until(more_checks, 10), "checks did not continue after restart"
    finally:
        first.stop()
        if second is not None:
            second.stop()


def test_restart_same_db_open_incident_stays_open_without_second(db_path):
    name = f"restart-down-{uuid.uuid4().hex}"
    bad_url = f"http://127.0.0.1:{_free_port()}/"  # nothing listens: failed checks
    first = _Instance(db_path)
    second = None
    try:
        first.wait_ready()
        status, mon = _call(
            "POST",
            f"{first.base}/api/monitors",
            {"name": name, "url": bad_url, "interval_seconds": 1, "timeout_seconds": 1},
        )
        assert status == 201
        mid = mon["id"]

        def is_down():
            s, m = _call("GET", f"{first.base}/api/monitors/{mid}")
            return s == 200 and m["state"] == "down"

        assert _wait_until(is_down, 15), "monitor never became down"
        _, incidents = _call("GET", f"{first.base}/api/incidents?open=true")
        mine = [i for i in incidents if i["monitor_id"] == mid]
        assert len(mine) == 1
        incident_id = mine[0]["id"]
        started_at = mine[0]["started_at"]
        first.stop()

        second = _Instance(db_path)
        second.wait_ready()

        # Let several more failed checks run after the restart.
        _, kept = _call("GET", f"{second.base}/api/monitors/{mid}/checks?limit=100")

        def more_checks():
            s, checks = _call(
                "GET", f"{second.base}/api/monitors/{mid}/checks?limit=100"
            )
            return s == 200 and len(checks) >= len(kept) + 2

        assert _wait_until(more_checks, 15), "checks did not continue after restart"

        _, incidents = _call("GET", f"{second.base}/api/incidents")
        mine = [i for i in incidents if i["monitor_id"] == mid]
        assert len(mine) == 1
        assert mine[0]["id"] == incident_id
        assert mine[0]["started_at"] == started_at
        assert mine[0]["ended_at"] is None
    finally:
        first.stop()
        if second is not None:
            second.stop()
