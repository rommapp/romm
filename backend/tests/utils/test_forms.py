"""What one submitted form may hold, whichever route reads it."""

from tempfile import SpooledTemporaryFile
from typing import Any

import pytest
from fastapi import FastAPI, Request, status
from fastapi.testclient import TestClient

from utils.forms import (
    FILES_KEPT_IN_MEMORY,
    LATER_FILE_MEMORY_BYTES,
    MAX_FORM_FIELDS,
    MAX_FORM_TEXT_BYTES,
)
from utils.router import APIRouter

EMPTY_FILE = {"unused": ("empty.bin", b"")}


@pytest.fixture
def client() -> TestClient:
    router = APIRouter()

    @router.post("/form")
    async def read(request: Request) -> dict[str, Any]:
        form = await request.form()
        files = [v for _, v in form.multi_items() if not isinstance(v, str)]
        rolled = [
            vars(f.file)["_rolled"]
            for f in files
            if isinstance(f.file, SpooledTemporaryFile)
        ]
        return {"fields": len(form.multi_items()) - len(files), "on_disk": rolled}

    form_app = FastAPI()
    form_app.include_router(router)
    return TestClient(form_app)


@pytest.mark.parametrize("files", [EMPTY_FILE, None], ids=["multipart", "urlencoded"])
def test_the_text_of_a_form_is_bounded_in_total(client: TestClient, files):
    fields = {name: "x" * (MAX_FORM_TEXT_BYTES // 4) for name in "abcd"}

    fits = client.post("/form", data=fields, files=files)
    over = client.post("/form", data={**fields, "e": "x"}, files=files)

    assert fits.status_code == status.HTTP_200_OK
    assert over.status_code == status.HTTP_413_CONTENT_TOO_LARGE


@pytest.mark.parametrize("files", [EMPTY_FILE, None], ids=["multipart", "urlencoded"])
def test_a_form_holds_a_bounded_number_of_fields(client: TestClient, files):
    fields = {f"f{i}": "x" for i in range(MAX_FORM_FIELDS)}

    fits = client.post("/form", data=fields, files=files)
    over = client.post("/form", data={**fields, "more": "x"}, files=files)

    assert fits.json()["fields"] == MAX_FORM_FIELDS
    assert over.status_code == status.HTTP_400_BAD_REQUEST


def test_later_files_of_a_form_move_to_disk_sooner(client: TestClient):
    content = b"x" * (LATER_FILE_MEMORY_BYTES + 1)
    files = [("files", (f"{i}.bin", content)) for i in range(FILES_KEPT_IN_MEMORY + 2)]

    on_disk = client.post("/form", files=files).json()["on_disk"]

    assert on_disk == [False] * FILES_KEPT_IN_MEMORY + [True, True]


def test_files_do_not_count_as_text(client: TestClient):
    files = {"file": ("a.bin", b"x" * (MAX_FORM_TEXT_BYTES + 1))}

    assert client.post("/form", files=files).status_code == status.HTTP_200_OK
