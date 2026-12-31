import pytest
from pydantic import ValidationError

from pulseboard.models import MonitorCreate, Summary


def test_defaults_and_strip():
    m = MonitorCreate(name="  Api  ", url="http://localhost:8000/x")
    assert m.name == "Api"
    assert (m.interval_seconds, m.timeout_seconds) == (60, 5)


@pytest.mark.parametrize("name", ["", "   "])
def test_empty_name(name):
    with pytest.raises(ValidationError):
        MonitorCreate(name=name, url="http://a.example")


@pytest.mark.parametrize(
    "url",
    ["ftp://a.example", "example.com", "/path", "http://", "http:///x", "http://h:99999", "javascript:alert(1)"],
)
def test_bad_urls(url):
    with pytest.raises(ValidationError):
        MonitorCreate(name="a", url=url)


@pytest.mark.parametrize("url", ["http://10.0.0.1/", "https://a.example/p?q=1", "HTTP://LOCALHOST"])
def test_good_urls(url):
    assert MonitorCreate(name="a", url=url).url == url


@pytest.mark.parametrize(
    "field,value",
    [("interval_seconds", 0), ("interval_seconds", 3601), ("timeout_seconds", 0),
     ("timeout_seconds", 31), ("interval_seconds", True), ("timeout_seconds", 1.5)],
)
def test_bad_numbers(field, value):
    with pytest.raises(ValidationError):
        MonitorCreate(name="a", url="http://a.example", **{field: value})


def test_bounds_ok():
    m = MonitorCreate(name="a", url="http://a.example", interval_seconds=3600, timeout_seconds=30)
    assert m.interval_seconds == 3600


def test_summary():
    assert Summary(total=1, up=0, down=0, unknown=1, paused=0).model_dump()["total"] == 1
