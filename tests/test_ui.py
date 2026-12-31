"""Tests for the web page served at ``/`` and its static files."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

from pulseboard.app import STATIC_DIR


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.inline_scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        self.tags.append((tag, attr))
        if attr.get("id"):
            self.ids.add(attr["id"])
        if tag == "script" and not attr.get("src"):
            self._in_script = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script and data.strip():
            self.inline_scripts.append(data)


def parse_page(html: str) -> _PageParser:
    parser = _PageParser()
    parser.feed(html)
    return parser


@pytest.fixture
def page(client) -> _PageParser:
    resp = client.get("/")
    assert resp.status_code == 200
    return parse_page(resp.text)


def app_js() -> str:
    return (STATIC_DIR / "app.js").read_text(encoding="utf-8")


# -- serving -----------------------------------------------------------------------


def test_index_served_as_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "<title>Pulseboard</title>" in resp.text


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/static/style.css", "text/css"), ("/static/app.js", "javascript")],
)
def test_static_assets_served(client, path, content_type):
    resp = client.get(path)
    assert resp.status_code == 200
    assert content_type in resp.headers["content-type"]
    assert resp.text.strip()


def test_page_references_local_assets(page):
    scripts = [a["src"] for t, a in page.tags if t == "script" and a.get("src")]
    styles = [a["href"] for t, a in page.tags if t == "link" and a.get("rel") == "stylesheet"]
    assert scripts == ["/static/app.js"]
    assert styles == ["/static/style.css"]


def test_no_files_from_other_sites():
    for name in ("index.html", "style.css", "app.js"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", text), name
        assert "@import" not in text, name
        assert not re.search(r"url\(\s*['\"]?(https?:)?//", text), name


def test_page_has_no_inline_scripts_and_a_strict_csp(page):
    assert page.inline_scripts == []
    csp = [
        a.get("content") or ""
        for t, a in page.tags
        if t == "meta" and (a.get("http-equiv") or "").lower() == "content-security-policy"
    ]
    assert csp, "page should declare a Content-Security-Policy"
    assert "script-src 'self'" in csp[0]
    assert "unsafe-inline" not in csp[0]
    # No inline event handler attributes either.
    for _tag, attrs in page.tags:
        assert not any(key.startswith("on") for key in attrs)


# -- page contents -----------------------------------------------------------------


def test_page_has_add_form(page):
    for element_id in ("add-form", "add-name", "add-url", "add-interval", "add-timeout"):
        assert element_id in page.ids
    inputs = {a.get("name") for t, a in page.tags if t == "input"}
    assert {"name", "url", "interval_seconds", "timeout_seconds"} <= inputs


def test_page_has_monitor_incident_summary_and_error_areas(page):
    assert {"monitors-body", "incidents-list", "summary", "error-banner", "error-text"} <= page.ids
    keys = {a.get("data-key") for _t, a in page.tags if a.get("data-key")}
    assert keys == {"total", "up", "down", "unknown", "paused"}


# -- behaviour of the script -------------------------------------------------------


def test_script_uses_the_api_for_every_action():
    js = app_js()
    assert '"/api/monitors"' in js
    assert "/api/incidents?open=true" in js
    assert '"/api/summary"' in js
    assert "/pause`" in js
    assert "/resume`" in js
    assert '"DELETE"' in js


def test_script_refreshes_at_least_every_five_seconds():
    match = re.search(r"const REFRESH_MS = (\d+);", app_js())
    assert match is not None
    assert 0 < int(match.group(1)) <= 5000


def test_script_never_renders_text_as_html():
    js = app_js()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in js, sink
    assert "textContent" in js


def test_script_shows_the_reason_from_detail():
    js = app_js()
    assert "body.detail" in js
    assert "showError(" in js


# -- the reasons the page shows come from the API as JSON ``detail`` ----------------


def test_refused_requests_have_a_detail_the_page_can_show(client):
    client.post("/api/monitors", json={"name": "Shop", "url": "https://example.com/"})

    dup = client.post("/api/monitors", json={"name": " shop ", "url": "https://example.com/"})
    assert dup.status_code == 409
    assert isinstance(dup.json()["detail"], str) and dup.json()["detail"]

    bad = client.post("/api/monitors", json={"name": "X", "url": "ftp://example.com/"})
    assert bad.status_code == 422
    detail = bad.json()["detail"]
    assert isinstance(detail, list)
    assert all("msg" in item and "loc" in item for item in detail)

    missing = client.post("/api/monitors/999/pause")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Monitor 999 not found"


def test_html_like_names_are_stored_and_returned_verbatim(client):
    name = '<img src=x onerror="alert(1)">'
    resp = client.post("/api/monitors", json={"name": name, "url": "https://example.com/"})
    assert resp.status_code == 201
    assert client.get("/api/monitors").json()[0]["name"] == name
