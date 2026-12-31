import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Criterion (AC#12): GET / returns a web page without files from other sites.
# The page must be HTML and reference only local assets (no external hosts).

import re
import urllib.error
import urllib.request


def _get(path):
    base_url = os.environ["TFACTORY_TARGET_URL"]
    req = urllib.request.Request(f"{base_url}{path}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def test_index_page_get_root_returns_200_html():
    status, headers, body = _get("/")
    assert status == 200
    assert "text/html" in headers.get("Content-Type", "")
    assert "<html" in body.lower()


def test_index_page_references_only_local_assets():
    status, _headers, body = _get("/")
    assert status == 200
    refs = re.findall(
        r"""(?:src|href)\s*=\s*["']([^"']+)["']""", body, flags=re.IGNORECASE
    )
    external = [
        r
        for r in refs
        if re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//", r)
        and not r.lower().startswith(("mailto:", "javascript:"))
    ]
    assert external == []
    css_urls = re.findall(r"""url\(\s*["']?([^"')]+)""", body, flags=re.IGNORECASE)
    assert [u for u in css_urls if re.match(r"^(?:https?:)?//", u)] == []
