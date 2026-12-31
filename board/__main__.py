"""Run the single-process board. The reverse proxy handles TLS and the outer request budget."""

import logging
import os
import sqlite3
import sys

import uvicorn

from .config import Settings


def main():
    os.umask(0o077)
    try:
        config = Settings.from_env()
    except ValueError as exc:
        print(f"Cannot start Crew: {exc}", file=sys.stderr)
        return 2
    from .app import create_app

    for name in ("httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        app = create_app(config)
    except (OSError, sqlite3.Error) as exc:
        print(f"Cannot open Crew storage: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(
        app,
        host=config.bind,
        port=config.port,
        workers=1,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        ws="none",
        limit_concurrency=320,
        backlog=256,
        timeout_keep_alive=10,
        timeout_graceful_shutdown=30,
        lifespan="on",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
