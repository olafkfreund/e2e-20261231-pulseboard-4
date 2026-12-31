"""End-to-end tests: the real service process (``python -m pulseboard``) over HTTP.

These tests start the service the way a user does, point monitors at a local HTTP
server whose answer the test can switch, and follow a monitor through its whole
life: added, up, down with an incident, restart of the service with the same
database file, recovery, pause, resume and delete.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
START_TIMEOUT = 15.0


# -- helpers -----------------------------------------------------------------------


class SwitchableServer:
    """A local HTTP server that answers every request with ``status``.

    The test changes ``status`` to make a monitored address fail or recover.
    """

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self._lock = threading.Lock()
        self._hits = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/"

    @property
    def hits(self) -> int:
        with self._lock:
            return self._hits

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        target = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                with target._lock:
                    target._hits += 1
                status = target.status
                body = f"status {status}\n".encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        return Handler


@pytest.fixture
def switchable() -> Iterator[SwitchableServer]:
    server = SwitchableServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(predicate: Callable[[], Any], timeout: float = 5.0, step: float = 0.05) -> float:
    """Wait until ``predicate()`` is true; return the elapsed seconds."""
    start = time.perf_counter()
    while not predicate():
        if time.perf_counter() - start > timeout:
            raise AssertionError("condition not met in time")
        time.sleep(step)
    return time.perf_counter() - start


class Service:
    """A running ``python -m pulseboard`` process and an HTTP client for it."""

    def __init__(self, proc: subprocess.Popen[bytes], base_url: str) -> None:
        self.proc = proc
        self.base_url = base_url
        self.http = httpx.Client(base_url=base_url, timeout=5)

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.http.get(path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.http.post(path, **kwargs)

    def delete(self, path: str) -> httpx.Response:
        return self.http.delete(path)

    def monitor(self, monitor_id: int) -> dict[str, Any]:
        resp = self.get(f"/api/monitors/{monitor_id}")
        assert resp.status_code == 200, resp.text
        return resp.json()

    def checks(self, monitor_id: int, limit: int = 100) -> list[dict[str, Any]]:
        resp = self.get(f"/api/monitors/{monitor_id}/checks", params={"limit": limit})
        assert resp.status_code == 200, resp.text
        return resp.json()

    def incidents(self, open_only: bool = False) -> list[dict[str, Any]]:
        params = {"open": "true"} if open_only else {}
        resp = self.get("/api/incidents", params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()


@contextmanager
def run_service(db: Path, port: int, *extra: str) -> Iterator[Service]:
    """Start the service, wait until ``/health`` answers, and stop it afterwards."""
    args = ["--port", str(port), "--db", str(db), *extra]
    env = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "pulseboard", *args],
        cwd=db.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    service = Service(proc, f"http://127.0.0.1:{port}")
    try:
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            if proc.poll() is not None:
                pytest.fail(f"service exited: {proc.stderr.read().decode()}")
            try:
                if service.get("/health", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                pytest.fail("service did not start in time")
            time.sleep(0.1)
        yield service
    finally:
        service.http.close()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stderr.close()


# -- tests -------------------------------------------------------------------------


def test_full_monitor_lifecycle_across_restart(tmp_path, switchable):
    db = tmp_path / "pulse.db"
    port = free_port()
    assert not db.exists()

    # First run: add a monitor, see it go up, then down with one incident.
    with run_service(db, port) as svc:
        assert db.is_file()
        assert svc.get("/health").json() == {"status": "ok"}

        resp = svc.post(
            "/api/monitors",
            json={"name": "  Shop  ", "url": switchable.url, "interval_seconds": 1},
        )
        assert resp.status_code == 201, resp.text
        mon = resp.json()
        mid = mon["id"]
        assert mon["name"] == "Shop"
        assert (mon["paused"], mon["state"], mon["last_checked_at"]) == (False, "unknown", None)

        dup = svc.post("/api/monitors", json={"name": "shop", "url": switchable.url})
        assert dup.status_code == 409
        assert "detail" in dup.json()

        elapsed = wait_until(lambda: svc.monitor(mid)["state"] == "up", timeout=3)
        assert elapsed < 2
        assert svc.monitor(mid)["last_checked_at"].endswith("Z")
        assert svc.get("/api/summary").json() == {
            "total": 1, "up": 1, "down": 0, "unknown": 0, "paused": 0
        }

        switchable.status = 500
        n_ok = len(svc.checks(mid))
        wait_until(lambda: svc.monitor(mid)["state"] == "down", timeout=6)
        open_incidents = svc.incidents(open_only=True)
        assert len(open_incidents) == 1
        incident = open_incidents[0]
        assert incident["monitor_id"] == mid
        assert incident["ended_at"] is None

        # started_at is the time of the first of the two failed checks
        oldest_first = list(reversed(svc.checks(mid)))
        first_failed = oldest_first[n_ok]
        assert first_failed["ok"] is False
        assert first_failed["status_code"] == 500
        assert first_failed["error"]
        assert incident["started_at"] == first_failed["at"]
        checks_before_stop = len(svc.checks(mid))

    # Second run with the same database: data is still there, the incident stays
    # open while the address keeps failing, and checks go on by themselves.
    with run_service(db, port) as svc:
        assert [m["id"] for m in svc.get("/api/monitors").json()] == [mid]
        assert svc.monitor(mid)["state"] == "down"
        assert svc.incidents(open_only=True) == [incident]

        wait_until(lambda: len(svc.checks(mid)) >= checks_before_stop + 2, timeout=6)
        assert svc.monitor(mid)["state"] == "down"
        assert svc.incidents() == [incident]

        # Recovery: the next ok check ends the incident and the monitor is up again.
        switchable.status = 204
        wait_until(lambda: svc.monitor(mid)["state"] == "up", timeout=4)
        incidents = svc.incidents()
        assert len(incidents) == 1
        assert incidents[0]["id"] == incident["id"]
        assert incidents[0]["started_at"] == incident["started_at"]
        assert incidents[0]["ended_at"] is not None
        assert svc.incidents(open_only=True) == []
        latest = svc.checks(mid, limit=1)
        assert len(latest) == 1
        assert latest[0]["ok"] is True
        assert latest[0]["status_code"] == 204

        # Pause: no further checks; summary counts the monitor only as paused.
        paused = svc.post(f"/api/monitors/{mid}/pause")
        assert paused.status_code == 200
        assert paused.json()["paused"] is True
        time.sleep(0.5)  # let a check that was already started finish
        hits = switchable.hits
        time.sleep(1.5)
        assert switchable.hits == hits
        assert svc.get("/api/summary").json() == {
            "total": 1, "up": 0, "down": 0, "unknown": 0, "paused": 1
        }

        # Resume: the next check comes within 2 seconds.
        resumed = svc.post(f"/api/monitors/{mid}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["paused"] is False
        elapsed = wait_until(lambda: switchable.hits > hits, timeout=3)
        assert elapsed < 2

        # Delete removes the monitor with its checks and incidents.
        assert svc.delete(f"/api/monitors/{mid}").status_code == 204
        assert svc.get(f"/api/monitors/{mid}").status_code == 404
        assert svc.get(f"/api/monitors/{mid}/checks").status_code == 404
        assert svc.get("/api/monitors").json() == []
        assert svc.incidents() == []

    # Third run: the deletion was stored too.
    with run_service(db, port) as svc:
        assert svc.get("/api/monitors").json() == []
        assert svc.incidents() == []


def test_slow_address_does_not_delay_other_monitors(tmp_path, target_server):
    with run_service(tmp_path / "pulse.db", free_port()) as svc:
        slow = svc.post(
            "/api/monitors",
            json={
                "name": "Slow",
                "url": target_server.url("/slow/4"),
                "interval_seconds": 1,
                "timeout_seconds": 10,
            },
        ).json()
        fast = svc.post(
            "/api/monitors",
            json={"name": "Fast", "url": target_server.url("/fast"), "interval_seconds": 1},
        ).json()
        wait_until(lambda: len(svc.checks(fast["id"])) >= 3, timeout=3.8)
        assert svc.checks(slow["id"]) == []
        assert svc.monitor(fast["id"])["state"] == "up"
        assert svc.monitor(slow["id"])["state"] == "unknown"


def test_redirect_and_unreachable_address_fail(tmp_path, target_server, closed_port_url):
    with run_service(tmp_path / "pulse.db", free_port()) as svc:
        redirect = svc.post(
            "/api/monitors", json={"name": "Redirect", "url": target_server.url("/redirect")}
        ).json()
        closed = svc.post("/api/monitors", json={"name": "Closed", "url": closed_port_url}).json()

        wait_until(lambda: svc.checks(redirect["id"]) and svc.checks(closed["id"]), timeout=3)
        moved = svc.checks(redirect["id"])[0]
        assert moved["ok"] is True  # 302 is within 200..399 and is not followed
        assert moved["status_code"] == 302
        assert target_server.hits["/status/500"] == 0

        refused = svc.checks(closed["id"])[0]
        assert refused["ok"] is False
        assert refused["status_code"] is None
        assert refused["error"]


def test_web_page_and_error_responses(tmp_path):
    with run_service(tmp_path / "pulse.db", free_port()) as svc:
        page = svc.get("/")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert "Pulseboard" in page.text
        for asset in ("/static/app.js", "/static/style.css"):
            assert svc.get(asset).status_code == 200

        bad = svc.post("/api/monitors", json={"name": "X", "url": "ftp://example.com/"})
        assert bad.status_code == 422
        assert "detail" in bad.json()
        missing = svc.get("/api/monitors/999")
        assert missing.status_code == 404
        assert "detail" in missing.json()
        unknown = svc.get("/no/such/route")
        assert unknown.status_code == 404
        assert "detail" in unknown.json()


def _non_loopback_addresses() -> list[str]:
    """Addresses of this machine on which a service bound to 127.0.0.1 is not reachable."""
    addresses = []
    if sys.platform.startswith("linux"):
        addresses.append("127.0.0.2")  # loopback range, but not 127.0.0.1
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # no packet is sent for UDP connect
            own = sock.getsockname()[0]
        if not own.startswith("127."):
            addresses.append(own)
    except OSError:
        pass
    return addresses


def test_default_host_is_loopback_only(tmp_path):
    addresses = _non_loopback_addresses()
    if not addresses:
        pytest.skip("no address other than 127.0.0.1 to test against")
    port = free_port()
    with run_service(tmp_path / "pulse.db", port):
        for address in addresses:
            with pytest.raises(httpx.TransportError):
                httpx.get(f"http://{address}:{port}/health", timeout=2)
