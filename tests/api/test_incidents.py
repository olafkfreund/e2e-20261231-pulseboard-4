import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#7): GET /api/incidents returns incidents newest first;
# the open=true filter returns only open incidents.


try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None
    import json
    import urllib.error
    import urllib.request


def _request(method, path, json_body=None):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    url = f"{base_url}{path}"
    if httpx is not None:
        resp = httpx.request(method, url, json=json_body, timeout=10)
        body = resp.json() if resp.content else None
        return resp.status_code, body
    data = None
    headers = {}
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, (json.loads(raw) if raw else None)
        except ValueError:
            return e.code, None


def _items(body):
    if isinstance(body, dict):
        for key in ("incidents", "items", "data", "results"):
            if key in body:
                return body[key]
    return body


def test_incidents_list_returns_200_and_list():
    status, body = _request("GET", "/api/incidents")
    assert status == 200
    assert isinstance(_items(body), list)


def test_incidents_list_is_newest_first():
    status, body = _request("GET", "/api/incidents")
    assert status == 200
    items = _items(body)
    times = [
        i.get("started_at") or i.get("opened_at") or i.get("created_at")
        for i in items
    ]
    times = [t for t in times if t is not None]
    assert times == sorted(times, reverse=True)


def test_incidents_open_true_returns_only_open_incidents():
    status, body = _request("GET", "/api/incidents?open=true")
    assert status == 200
    items = _items(body)
    assert isinstance(items, list)
    for inc in items:
        resolved = inc.get("resolved_at", inc.get("ended_at"))
        assert resolved is None
