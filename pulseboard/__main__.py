"""Command line entry point: ``python -m pulseboard``.

Starts the web service with the background scheduler. The defaults are
``--host 127.0.0.1 --port 8000 --db pulseboard.db``; without ``--host`` the service is
reachable from this machine only. A missing database file is created on start.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from collections.abc import Sequence

import uvicorn

from pulseboard import __version__
from pulseboard.app import DEFAULT_DB_PATH, create_app
from pulseboard.db import Database

logger = logging.getLogger("pulseboard")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be between 0 and 65535, got {port}")
    return port


def _non_empty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pulseboard",
        description="Pulseboard uptime monitor: web dashboard, JSON API and checker.",
    )
    parser.add_argument(
        "--host",
        type=_non_empty,
        default=DEFAULT_HOST,
        help=f"address to listen on (default: {DEFAULT_HOST}, this machine only)",
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        help=f"port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--db",
        type=_non_empty,
        default=DEFAULT_DB_PATH,
        help=f"SQLite database file, created when missing (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument("--version", action="version", version=f"pulseboard {__version__}")
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the service until it is stopped; returns the process exit code."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")

    # Open the database once up front so an unusable path fails with a clear message
    # instead of a traceback from the application startup. This also creates the file.
    try:
        Database(args.db).close()
    except (OSError, sqlite3.Error) as exc:
        logger.error("Cannot open database %s: %s", args.db, exc)
        return 1

    logger.info(
        "Pulseboard %s on http://%s:%d (database %s)", __version__, args.host, args.port, args.db
    )
    uvicorn.run(create_app(args.db), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
