import re

import pytest
from fastapi import FastAPI, UploadFile
from main import app
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send
from urllib3 import encode_multipart_formdata

from handler.middleware.upload_size_middleware import (
    OWN_LIMIT_PATHS,
    BodySizeLimitMiddleware,
    UploadSizeLimitMiddleware,
)
from models.user import KIOSK_USER_ID, Role, User


def create_test_app(max_size: int) -> Starlette:
    async def handler(request: Request) -> JSONResponse:
        body = await request.body()
        return JSONResponse({"received": len(body)})

    return Starlette(
        routes=[
            Route("/api/saves", handler, methods=["GET", "POST"]),
            Route("/api/roms", handler, methods=["POST"]),
        ],
        middleware=[
            Middleware(
                UploadSizeLimitMiddleware,
                max_size=max_size,
                paths=[re.compile(r"^/api/saves")],
            )
        ],
    )


class TestUploadSizeLimitMiddleware:
    def test_rejects_oversized_body(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post("/api/saves", content=b"x" * 11)

        assert response.status_code == 413
        assert "maximum allowed size" in response.json()["detail"]

    def test_allows_body_at_the_limit(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post("/api/saves", content=b"x" * 10)

        assert response.status_code == 200
        assert response.json() == {"received": 10}

    def test_rejects_malformed_content_length(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post(
            "/api/saves", content=b"x", headers={"content-length": "not-a-number"}
        )

        assert response.status_code == 400

    def test_ignores_unguarded_paths(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post("/api/roms", content=b"x" * 100)

        assert response.status_code == 200

    def test_ignores_safe_methods(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.get("/api/saves")

        assert response.status_code == 200

    def test_disabled_when_max_size_is_zero(self):
        client = TestClient(create_test_app(max_size=0))
        response = client.post("/api/saves", content=b"x" * 100)

        assert response.status_code == 200

    def test_rejects_chunked_body_past_the_limit(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post("/api/saves", content=iter([b"x" * 6, b"x" * 5]))

        assert response.status_code == 413
        assert "maximum allowed size" in response.text

    def test_allows_chunked_body_at_the_limit(self):
        client = TestClient(create_test_app(max_size=10))
        response = client.post("/api/saves", content=iter([b"x" * 5, b"x" * 5]))

        assert response.status_code == 200
        assert response.json() == {"received": 10}

    def test_rejects_chunked_multipart_upload_past_the_limit(self):
        app = FastAPI()

        @app.post("/api/saves")
        async def upload(file: UploadFile) -> dict[str, int]:
            return {"received": len(await file.read())}

        app.add_middleware(
            UploadSizeLimitMiddleware, max_size=100, paths=[re.compile(r"^/api/saves")]
        )
        body, content_type = encode_multipart_formdata(
            {"file": ("save.srm", b"x" * 200)}
        )
        response = TestClient(app).post(
            "/api/saves", content=iter([body]), headers={"content-type": content_type}
        )

        assert response.status_code == 413


def _body_limit_client(user: object | None) -> TestClient:
    async def handler(request: Request) -> JSONResponse:
        return JSONResponse({"received": len(await request.body())})

    class SignIn:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            if user is not None:
                scope["user"] = user
            await self.app(scope, receive, send)

    methods = ["POST", "PUT", "DELETE"]
    return TestClient(
        Starlette(
            routes=[Route("/{path:path}", handler, methods=methods)],
            middleware=[
                Middleware(SignIn),
                Middleware(BodySizeLimitMiddleware, max_size=20, anonymous_max_size=10),
            ],
        )
    )


def _user(user_id: int = 1) -> User:
    return User(id=user_id, username="u", role=Role.USER)


BODIES = {
    "declared": lambda size: b"x" * size,
    "chunked": lambda size: iter([b"x" * 6, b"x" * (size - 6)]),
}


@pytest.mark.parametrize("body", BODIES.values(), ids=BODIES)
class TestBodySizeLimitMiddleware:
    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
    def test_bounds_a_body_on_any_method(self, body, method):
        client = _body_limit_client(_user())

        allowed = client.request(method, "/api/roms/delete", content=body(20))
        refused = client.request(method, "/api/roms/delete", content=body(21))

        assert (allowed.status_code, refused.status_code) == (200, 413)

    def test_leaves_a_signed_in_upload_to_its_own_limit(self, body):
        response = _body_limit_client(_user()).post("/api/saves", content=body(100))

        assert response.status_code == 200

    @pytest.mark.parametrize("path", ["/api/setup/platforms", "/api/saves"])
    def test_a_signed_out_caller_gets_less_even_on_an_upload(self, body, path):
        client = _body_limit_client(None)

        assert client.post(path, content=body(10)).status_code == 200
        assert client.post(path, content=body(11)).status_code == 401

    def test_a_kiosk_visitor_gets_no_more_than_a_signed_out_caller(self, body):
        client = _body_limit_client(_user(KIOSK_USER_ID))

        assert client.post("/api/saves", content=body(11)).status_code == 413

    def test_a_kiosk_visitor_can_upload_a_patch(self, body):
        client = _body_limit_client(_user(KIOSK_USER_ID))

        assert client.post("/api/roms/7/patch", content=body(100)).status_code == 200

    def test_leaves_socket_transports_alone(self, body):
        response = _body_limit_client(None).post("/ws/socket.io/", content=body(100))

        assert response.status_code == 200


# Handlers that read `request.stream()` or `request.form()` document no file body.
UNDOCUMENTED_UPLOADS = {
    "/api/snapshots",
    "/api/roms/{id}/manuals",
    "/api/roms/{id}/manuals/files",
    "/api/roms/{id}/walkthroughs/files",
    "/api/roms/{id}/soundtracks",
    "/api/roms/{id}/screenshots",
    "/api/roms/upload/{upload_id}",
    "/api/users/{id}",
}
SYNC_MANIFEST = "/api/sync/negotiate"


def test_only_a_file_or_a_sync_manifest_gets_a_limit_of_its_own():
    takes_files: set[str] = set()
    takes_none: set[str] = set()
    for path, operations in app.openapi()["paths"].items():
        for method in {"post", "put", "patch"} & operations.keys():
            content = operations[method].get("requestBody", {}).get("content", {})
            if "multipart/form-data" in content or path in UNDOCUMENTED_UPLOADS:
                takes_files.add(path)
            elif content and path not in takes_files:
                takes_none.add(path)

    def has_own_limit(path: str) -> bool:
        concrete = re.sub(r"\{[^}]*\}", "7", path)
        return any(
            pattern.match(concrete) and pattern.match(concrete + "/")
            for pattern in OWN_LIMIT_PATHS
        )

    # One path can take a file on one method and JSON on another.
    assert {path for path in takes_files if not has_own_limit(path)} == set()
    assert {path for path in takes_none - takes_files if has_own_limit(path)} == {
        SYNC_MANIFEST
    }
