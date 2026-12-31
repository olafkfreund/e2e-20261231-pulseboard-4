# Criterion (AC#2): MonitorCreate with an empty name or a non-absolute-http url is invalid;
# name is trimmed/empty rejected, and only absolute http/https urls are accepted.

import pytest
from pydantic import ValidationError

from pulseboard.models import MonitorCreate


def test_monitor_create_valid_http_url_accepted():
    m = MonitorCreate(name="site", url="http://example.com")
    assert m.url.startswith("http://example.com")


def test_monitor_create_valid_https_url_accepted():
    m = MonitorCreate(name="site", url="https://example.com/path")
    assert m.url.startswith("https://example.com")


def test_monitor_create_name_is_trimmed():
    m = MonitorCreate(name="  site  ", url="https://example.com")
    assert m.name == "site"


@pytest.mark.parametrize("name", ["", "   ", "\t\n"], ids=["empty", "spaces", "whitespace"])
def test_monitor_create_empty_name_rejected(name):
    with pytest.raises(ValidationError):
        MonitorCreate(name=name, url="https://example.com")


@pytest.mark.parametrize(
    "url",
    ["", "example.com", "/relative/path", "ftp://example.com", "javascript:alert(1)", "http://", "file:///etc/passwd"],
    ids=["empty", "no-scheme", "relative", "ftp", "javascript", "no-host", "file"],
)
def test_monitor_create_non_absolute_http_url_rejected(url):
    with pytest.raises(ValidationError):
        MonitorCreate(name="site", url=url)
