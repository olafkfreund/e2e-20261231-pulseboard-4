"""UTC timestamp helpers using second-resolution ISO-8601 strings."""

from datetime import UTC, datetime

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    """Current aware UTC datetime truncated to seconds."""
    return datetime.now(UTC).replace(microsecond=0)


def format_ts(dt: datetime) -> str:
    """Format a datetime as 'YYYY-MM-DDTHH:MM:SSZ' (naive is assumed UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime(TS_FORMAT)


def parse_ts(value: str) -> datetime:
    """Parse 'YYYY-MM-DDTHH:MM:SSZ' into an aware UTC datetime."""
    return datetime.strptime(value, TS_FORMAT).replace(tzinfo=UTC)


def utcnow_str() -> str:
    """Current UTC time as a formatted timestamp string."""
    return format_ts(utcnow())
