import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#2): POST /api/monitors returns 201 with the monitor and defaults
# (paused false, state unknown, last_checked_at null).
import json
import urllib.error
import urllib.request
import uuid


def _request(method, path, payload=None):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        return e.code, None


def test_create_monitor_valid_payload_returns_201_with_defaults():
    name = f"mon-{uuid.uuid4().hex}"
    status, body = _request(
        "POST", "/api/monitors", {"name": name, "url": "http://example.com"}
    )
    try:
        assert status == 201
        assert body["name"] == name
        assert body["paused"] is False
        assert body["state"] == "unknown"
        assert body["last_checked_at"] is None
    finally:
        if body and "id" in body:
            _request("DELETE", f"/api/monitors/{body['id']}")
