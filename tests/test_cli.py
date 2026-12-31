"""Tests for the command line entry point (``python -m pulseboard``)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from pulseboard import __main__ as cli

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace ``uvicorn.run`` so ``main`` returns instead of serving."""
    calls: dict[str, Any] = {}

    def run(app: Any, **kwargs: Any) -> None:
        calls["app"] = app
        calls.update(kwargs)

    monkeypatch.setattr(cli.uvicorn, "run", run)
    return calls


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# -- argument parsing --------------------------------------------------------------


def test_defaults():
    args = cli.parse_args([])
    assert args.host == "127.0.0.1"
    assert args.port == 8000
    assert args.db == "pulseboard.db"


def test_explicit_options():
    args = cli.parse_args(["--host", "0.0.0.0", "--port", "9100", "--db", "x/y.db"])
    assert (args.host, args.port, args.db) == ("0.0.0.0", 9100, "x/y.db")


@pytest.mark.parametrize("port", ["-1", "65536", "abc", ""])
def test_invalid_port_is_rejected(port, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(["--port", port])
    assert exc.value.code == 2
    assert "--port" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--host", "--db"])
def test_empty_values_are_rejected(option):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args([option, " "])
    assert exc.value.code == 2


# -- main --------------------------------------------------------------------------


def test_main_uses_defaults(fake_run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 0
    assert fake_run["host"] == "127.0.0.1"
    assert fake_run["port"] == 8000
    assert (tmp_path / "pulseboard.db").is_file()


def test_main_creates_missing_database(fake_run, tmp_path):
    db = tmp_path / "nested" / "dir" / "pulse.db"
    assert cli.main(["--port", "8123", "--db", str(db)]) == 0
    assert db.is_file()
    assert fake_run["port"] == 8123
    assert fake_run["app"].title == "Pulseboard"


def test_main_reports_unusable_database(fake_run, tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    assert cli.main(["--db", str(blocker / "pulse.db")]) == 1
    assert "app" not in fake_run
    assert "Cannot open database" in caplog.text


# -- real process ------------------------------------------------------------------


def test_module_starts_service(tmp_path):
    db = tmp_path / "service.db"
    port = free_port()
    env = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "pulseboard", "--port", str(port), "--db", str(db)],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15
        resp = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"service exited: {proc.stderr.read().decode()}")
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except httpx.TransportError:
                time.sleep(0.1)
        assert resp is not None, "service did not start in time"
        assert resp.json() == {"status": "ok"}
        assert db.is_file()

        created = httpx.post(
            f"http://127.0.0.1:{port}/api/monitors",
            json={"name": "Self", "url": f"http://127.0.0.1:{port}/health"},
            timeout=5,
        )
        assert created.status_code == 201, created.text
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stderr.close()
