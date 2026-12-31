"""HTTP probe: one GET request per check, redirects not followed.

A check is ok when a response with a status from 200 to 399 arrives within
``timeout_seconds``. Any other status, a timeout or a connection error is a
failed check, and ``error`` explains why.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from pulseboard.timeutil import utcnow_str

USER_AGENT = "Pulseboard/0.1 (uptime monitor)"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of a single probe."""

    at: str
    ok: bool
    status_code: int | None
    duration_ms: int
    error: str | None


def make_client() -> httpx.AsyncClient:
    """Create an HTTP client suited for probing.

    Redirects are not followed and proxy settings from the environment are
    ignored, so private and loopback addresses are reached directly.
    """
    return httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": USER_AGENT},
    )


def _describe(exc: BaseException) -> str:
    text = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {text}" if text else name


async def _get_status(client: httpx.AsyncClient, url: str, timeout: float) -> int:
    request = client.build_request("GET", url, timeout=httpx.Timeout(timeout))
    # Only the status line and headers are needed; the body is not read.
    response = await client.send(request, stream=True, follow_redirects=False)
    try:
        return response.status_code
    finally:
        await response.aclose()


async def probe(
    url: str,
    timeout_seconds: float,
    client: httpx.AsyncClient | None = None,
) -> ProbeResult:
    """Send one GET request to ``url`` and classify the outcome.

    Never raises for network problems; they are reported in the result.
    Cancellation of the calling task is propagated.
    """
    at = utcnow_str()
    start = time.perf_counter()
    status_code: int | None = None
    error: str | None = None

    owns_client = client is None
    if client is None:
        client = make_client()
    try:
        # The overall deadline covers connecting and receiving the headers.
        async with asyncio.timeout(timeout_seconds):
            status_code = await _get_status(client, url, timeout_seconds)
    except (TimeoutError, httpx.TimeoutException):
        error = f"Timeout: no response within {_format_seconds(timeout_seconds)} s"
    except httpx.ConnectError as exc:
        error = f"Connection failed: {_describe(exc)}"
    except httpx.HTTPError as exc:
        error = f"Request failed: {_describe(exc)}"
    except (OSError, ValueError) as exc:
        error = f"Request failed: {_describe(exc)}"
    finally:
        if owns_client:
            await client.aclose()

    duration_ms = max(0, round((time.perf_counter() - start) * 1000))

    if status_code is not None:
        ok = 200 <= status_code <= 399
        if not ok:
            error = f"Unexpected status {status_code}"
    else:
        ok = False
        if error is None:  # pragma: no cover - defensive
            error = "No response"

    return ProbeResult(
        at=at,
        ok=ok,
        status_code=status_code,
        duration_ms=duration_ms,
        error=None if ok else error,
    )


def _format_seconds(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"
