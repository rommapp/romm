#!/usr/bin/env python3
"""Regenerate the frontend's API types from this checkout's running backend.

Run it with `npm run generate:branch` from `frontend/`.
"""

import os
import socket
import subprocess  # nosec B404
import sys
import tempfile
import threading
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

FRONTEND_PATH = Path(__file__).resolve().parents[2] / "frontend"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """The app's own lifespan without its Redis work, which other checkouts share."""
    from utils.context import ctx_httpx_client, initialize_context

    async with initialize_context():
        app.state.httpx_client = ctx_httpx_client.get()
        yield


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    """Serve the app on a free port, yielding its base URL."""
    app.router.lifespan_context = _lifespan
    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, args=([listener],))
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join()


def main() -> int:
    with tempfile.TemporaryDirectory() as base_path:
        # Set before the app is imported. Nothing connects to the database.
        os.environ.update(
            {"ROMM_BASE_PATH": base_path, "ROMM_AUTH_SECRET_KEY": "0" * 64},
            **dict.fromkeys(("DB_HOST", "DB_USER", "DB_PASSWD", "DB_NAME"), "unused"),
        )
        from main import app

        with serve(app) as url:
            # The last --input wins, so package.json keeps the generator's flags.
            return subprocess.run(  # nosec B603 B607
                ["npm", "run", "generate", "--", "--input", f"{url}/openapi.json"],
                cwd=FRONTEND_PATH,
                check=False,
            ).returncode


if __name__ == "__main__":
    sys.exit(main())
