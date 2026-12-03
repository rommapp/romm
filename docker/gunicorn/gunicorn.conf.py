"""Gunicorn hooks for a preloaded app whose memory the workers share."""

import gc
from typing import Any

# Collecting during the import would leave holes that later allocations fill,
# copying shared pages, so the GC stays off until everything is frozen.
gc.disable()


def when_ready(server: Any) -> None:
    from main import app

    # Built here, the schema is shared instead of costing every worker ~30 MB on
    # the first /openapi.json request.
    app.openapi()
    # Frozen objects are never scanned, so a collection doesn't copy their pages.
    gc.freeze()
    gc.enable()


def post_fork(server: Any, worker: Any) -> None:
    from handler.database.base_handler import sync_engine

    # Drops pooled connections inherited from the master without closing them.
    sync_engine.dispose(close=False)
