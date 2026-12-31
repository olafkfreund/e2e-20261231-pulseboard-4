"""FastAPI application: JSON API, web page and the background scheduler.

:func:`create_app` builds the application. The database is opened (and created when
missing) when the application starts, and the scheduler runs in the same event loop
for as long as the application runs. Every error response is JSON with a ``detail``
field, including unknown routes and unexpected server errors.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from pulseboard import __version__
from pulseboard.checker import probe
from pulseboard.db import Database, DuplicateNameError
from pulseboard.models import Check, Incident, Monitor, MonitorCreate, Summary
from pulseboard.scheduler import DEFAULT_TICK_SECONDS, ProbeFunc, Scheduler

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
DEFAULT_DB_PATH = "pulseboard.db"

# SQLite integers are signed 64 bit; larger ids cannot exist.
_MAX_ID = 2**63 - 1


def _db(request: Request) -> Database:
    return request.app.state.db


def _scheduler(request: Request) -> Scheduler | None:
    return request.app.state.scheduler


def _not_found(monitor_id: int) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Monitor {monitor_id} not found")


def _valid_id(monitor_id: int) -> bool:
    return 1 <= monitor_id <= _MAX_ID


async def _get_monitor_or_404(db: Database, monitor_id: int) -> dict[str, Any]:
    mon = await asyncio.to_thread(db.get_monitor, monitor_id) if _valid_id(monitor_id) else None
    if mon is None:
        raise _not_found(monitor_id)
    return mon


def create_app(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    run_scheduler: bool = True,
    tick_seconds: float = DEFAULT_TICK_SECONDS,
    probe_func: ProbeFunc = probe,
) -> FastAPI:
    """Build the Pulseboard application.

    ``run_scheduler=False`` serves the API without running any checks (useful in
    tests); ``tick_seconds`` and ``probe_func`` are passed on to the scheduler.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = await asyncio.to_thread(Database, db_path)
        scheduler: Scheduler | None = None
        app.state.db = db
        app.state.scheduler = None
        try:
            if run_scheduler:
                scheduler = Scheduler(db, tick_seconds=tick_seconds, probe_func=probe_func)
                await scheduler.start()
                app.state.scheduler = scheduler
            yield
        finally:
            if scheduler is not None:
                await scheduler.stop()
            db.close()

    app = FastAPI(title="Pulseboard", version=__version__, lifespan=lifespan)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error in %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    # -- health and web page ---------------------------------------------------------

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        page = STATIC_DIR / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=404, detail="Web page not found")
        return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")

    # -- monitors --------------------------------------------------------------------

    @app.post("/api/monitors", status_code=201)
    async def create_monitor(payload: MonitorCreate, request: Request) -> Monitor:
        try:
            mon = await asyncio.to_thread(
                _db(request).create_monitor,
                payload.name,
                payload.url,
                payload.interval_seconds,
                payload.timeout_seconds,
            )
        except DuplicateNameError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        scheduler = _scheduler(request)
        if scheduler is not None:
            scheduler.schedule_now(mon["id"])
        return Monitor(**mon)

    @app.get("/api/monitors")
    async def list_monitors(request: Request) -> list[Monitor]:
        monitors = await asyncio.to_thread(_db(request).list_monitors)
        return [Monitor(**m) for m in monitors]

    @app.get("/api/monitors/{monitor_id}")
    async def get_monitor(monitor_id: int, request: Request) -> Monitor:
        return Monitor(**await _get_monitor_or_404(_db(request), monitor_id))

    @app.delete("/api/monitors/{monitor_id}", status_code=204)
    async def delete_monitor(monitor_id: int, request: Request) -> Response:
        deleted = _valid_id(monitor_id) and await asyncio.to_thread(
            _db(request).delete_monitor, monitor_id
        )
        if not deleted:
            raise _not_found(monitor_id)
        scheduler = _scheduler(request)
        if scheduler is not None:
            scheduler.cancel(monitor_id)
        return Response(status_code=204)

    async def _set_paused(request: Request, monitor_id: int, paused: bool) -> Monitor:
        mon = (
            await asyncio.to_thread(_db(request).set_paused, monitor_id, paused)
            if _valid_id(monitor_id)
            else None
        )
        if mon is None:
            raise _not_found(monitor_id)
        scheduler = _scheduler(request)
        if scheduler is not None:
            if paused:
                scheduler.cancel(monitor_id)
            else:
                scheduler.schedule_now(monitor_id)
        return Monitor(**mon)

    @app.post("/api/monitors/{monitor_id}/pause")
    async def pause_monitor(monitor_id: int, request: Request) -> Monitor:
        return await _set_paused(request, monitor_id, True)

    @app.post("/api/monitors/{monitor_id}/resume")
    async def resume_monitor(monitor_id: int, request: Request) -> Monitor:
        return await _set_paused(request, monitor_id, False)

    @app.get("/api/monitors/{monitor_id}/checks")
    async def list_checks(
        monitor_id: int,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[Check]:
        db = _db(request)
        await _get_monitor_or_404(db, monitor_id)
        checks = await asyncio.to_thread(db.list_checks, monitor_id, limit)
        return [Check(**c) for c in checks]

    # -- incidents and summary -------------------------------------------------------

    @app.get("/api/incidents")
    async def list_incidents(
        request: Request,
        open_only: Annotated[bool, Query(alias="open")] = False,
    ) -> list[Incident]:
        incidents = await asyncio.to_thread(_db(request).list_incidents, open_only)
        return [Incident(**i) for i in incidents]

    @app.get("/api/summary")
    async def summary(request: Request) -> Summary:
        return Summary(**await asyncio.to_thread(_db(request).summary))

    return app
