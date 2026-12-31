"""Shared pytest fixtures."""

from __future__ import annotations

import socket
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pulseboard.app import create_app


class TargetServer:
    """A local HTTP server that monitors can be pointed at in tests.

    Routes:
      /status/<code>   respond with the given status code
      /slow/<seconds>  wait, then respond 200
      /redirect        respond 302 to /status/500 (must not be followed)
      anything else    respond 200
    """

    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()
        self.methods: list[str] = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def url(self, path: str = "/") -> str:
        return self.base_url + path

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _record(self, method: str, path: str) -> None:
        with self._lock:
            self.hits[path] += 1
            self.methods.append(method)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        target = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _respond(self, status: int, headers: dict[str, str] | None = None) -> None:
                body = f"status {status}\n".encode()
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self) -> None:
                target._record(self.command, self.path)
                parts = self.path.strip("/").split("/")
                try:
                    if parts[0] == "status" and len(parts) == 2:
                        self._respond(int(parts[1]))
                    elif parts[0] == "slow" and len(parts) == 2:
                        time.sleep(float(parts[1]))
                        self._respond(200)
                    elif parts[0] == "redirect":
                        self._respond(302, {"Location": "/status/500"})
                    else:
                        self._respond(200)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = _handle
            do_HEAD = _handle
            do_POST = _handle

        return Handler


@pytest.fixture
def target_server() -> Iterator[TargetServer]:
    server = TargetServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def closed_port_url() -> str:
    """A URL on 127.0.0.1 where nothing is listening."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/"


ClientFactory = Callable[..., TestClient]


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[ClientFactory]:
    """Factory for started API clients; each runs the app's startup and shutdown.

    Keyword arguments go to :func:`pulseboard.app.create_app`; ``db_path`` defaults
    to a file in the test's temporary directory. Clients are closed after the test.
    """
    clients: list[TestClient] = []

    def factory(**kwargs: Any) -> TestClient:
        kwargs.setdefault("db_path", tmp_path / "pulse.db")
        client = TestClient(create_app(**kwargs), raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    try:
        yield factory
    finally:
        for client in reversed(clients):
            client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: ClientFactory) -> TestClient:
    """API client without the background scheduler (no checks run by themselves)."""
    return make_client(run_scheduler=False)
