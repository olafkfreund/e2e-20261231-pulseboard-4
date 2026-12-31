# AC#4: ok for 200-399 within timeout; otherwise failed; redirects not followed
import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pulseboard.checker import probe


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.lstrip("/")
        if path == "slow":
            time.sleep(2)
            self.send_response(200)
            self.end_headers()
            return
        code = int(path)
        self.send_response(code)
        if 300 <= code < 400:
            self.send_header("Location", "/500")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _is_ok(result):
    return result.ok


@pytest.mark.parametrize(
    "code",
    [200, 204, 301, 302, 399],
    ids=["200", "204", "301-not-followed", "302-not-followed", "399"],
)
def test_probe_status_200_to_399_returns_ok(base_url, code):
    assert _is_ok(asyncio.run(probe(f"{base_url}/{code}", 5))) is True


@pytest.mark.parametrize(
    "code",
    [199 if False else 404, 400, 500, 503],
    ids=["404", "400", "500", "503"],
)
def test_probe_status_outside_200_to_399_returns_failed(base_url, code):
    assert _is_ok(asyncio.run(probe(f"{base_url}/{code}", 5))) is False


def test_probe_response_slower_than_timeout_returns_failed(base_url):
    assert _is_ok(asyncio.run(probe(f"{base_url}/slow", 1))) is False


def test_probe_connection_refused_returns_failed():
    assert _is_ok(asyncio.run(probe("http://127.0.0.1:1/", 2))) is False
