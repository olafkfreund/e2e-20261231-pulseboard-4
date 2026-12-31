import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#2): a duplicate name returns 409 (ignoring case and outer spaces);
# an empty name, a number out of range, or a non-http(s) url returns 422.
# Every error response is JSON with a `detail` field.
import json
import urllib.error
import urllib.request
import uuid


def _post(path, payload):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, None


def _delete(path):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    req = urllib.request.Request(f"{base_url}{path}", method="DELETE")
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except urllib.error.HTTPError:
        pass


@pytest.fixture
def created_ids():
    ids = []
    yield ids
    for monitor_id in ids:
        _delete(f"/api/monitors/{monitor_id}")


def _unique_name():
    return f"mon-{uuid.uuid4().hex}"


def _create_ok(name, created_ids):
    status, body = _post(
        "/api/monitors", {"name": name, "url": "http://127.0.0.1:9/"}
    )
    assert status == 201
    created_ids.append(body["id"])
    return body


@pytest.mark.parametrize(
    "transform",
    [
        lambda n: n,
        lambda n: n.upper(),
        lambda n: f"  {n}  ",
        lambda n: f" {n.upper()} ",
    ],
    ids=["exact", "upper-case", "outer-spaces", "upper-and-spaces"],
)
def test_create_monitor_duplicate_name_returns_409_with_detail(
    created_ids, transform
):
    name = _unique_name()
    _create_ok(name, created_ids)

    status, body = _post(
        "/api/monitors",
        {"name": transform(name), "url": "http://127.0.0.1:9/"},
    )

    assert status == 409
    assert "detail" in body


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"interval_seconds": 0},
        {"interval_seconds": 3601},
        {"timeout_seconds": 0},
        {"timeout_seconds": 31},
        {"url": "ftp://example.com/"},
        {"url": "example.com"},
        {"url": "/relative/path"},
    ],
    ids=[
        "empty-name",
        "interval-0",
        "interval-3601",
        "timeout-0",
        "timeout-31",
        "ftp-url",
        "no-scheme-url",
        "relative-url",
    ],
)
def test_create_monitor_invalid_input_returns_422_with_detail(
    created_ids, overrides
):
    payload = {"name": _unique_name(), "url": "http://127.0.0.1:9/"}
    payload.update(overrides)

    status, body = _post("/api/monitors", payload)

    if status == 201:
        created_ids.append(body["id"])
    assert status == 422
    assert "detail" in body
