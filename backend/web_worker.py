"""The ASGI worker Gunicorn runs."""

from uvicorn_worker import UvicornWorker  # type: ignore[import-untyped]

from config import MAX_SOCKET_MESSAGE_BYTES


class WebWorker(UvicornWorker):  # type: ignore[misc]
    """A Uvicorn worker that buffers no more of a WebSocket message than the app accepts."""

    CONFIG_KWARGS = UvicornWorker.CONFIG_KWARGS | {
        "ws_max_size": MAX_SOCKET_MESSAGE_BYTES
    }
