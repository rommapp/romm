"""Bounds on what one submitted form may hold in memory."""

from collections.abc import Callable, Coroutine
from contextlib import aclosing
from typing import Any, Final

from fastapi import HTTPException, Request, Response, status
from fastapi.routing import APIRoute
from python_multipart.multipart import parse_options_header
from starlette.datastructures import FormData
from starlette.formparsers import FormParser, MultiPartException, MultiPartParser

from handler.middleware.upload_size_middleware import MAX_BODY_BYTES

# The ROM edit form is the largest, with about 45 fields.
MAX_FORM_FIELDS: Final = 100
# One field may hold as much as a whole JSON body, and a ROM edit sends the
# metadata of many providers in one form.
MAX_FORM_TEXT_BYTES: Final = 2 * MAX_BODY_BYTES
# The first files of a form stay in memory up to 1 MiB each, and later ones only up
# to `LATER_FILE_MEMORY_BYTES`.
FILES_KEPT_IN_MEMORY: Final = 8
LATER_FILE_MEMORY_BYTES: Final = 64 * 1024


class _TextBudget:
    """The text one form has sent so far."""

    def __init__(self) -> None:
        self._used = 0

    def spend(self, size: int) -> None:
        self._used += size
        if self._used > MAX_FORM_TEXT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"The form's text exceeds the maximum allowed size of {MAX_FORM_TEXT_BYTES} bytes",
            )


class BoundedMultiPartParser(MultiPartParser):
    """A multipart parser that bounds the text and the files it holds in memory."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._text = _TextBudget()

    def on_headers_finished(self) -> None:
        if self._current_files >= FILES_KEPT_IN_MEMORY:
            self.spool_max_size = LATER_FILE_MEMORY_BYTES
        super().on_headers_finished()

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is None:
            self._text.spend(end - start)
        super().on_part_data(data, start, end)


class BoundedFormParser(FormParser):
    """A urlencoded form parser that bounds the text it holds in memory."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._text = _TextBudget()

    def on_field_data(self, data: bytes, start: int, end: int) -> None:
        self._text.spend(end - start)
        super().on_field_data(data, start, end)


_PARSERS: Final[dict[bytes, type[BoundedMultiPartParser | BoundedFormParser]]] = {
    b"multipart/form-data": BoundedMultiPartParser,
    b"application/x-www-form-urlencoded": BoundedFormParser,
}


class BoundedFormRequest(Request):
    """A request whose form is read by the bounded parsers."""

    async def _get_form(
        self,
        *,
        max_files: int | float = 1000,
        max_fields: int | float = MAX_FORM_FIELDS,
        max_part_size: int = MAX_BODY_BYTES,
    ) -> FormData:
        if self._form is not None:
            return self._form
        content_type, _ = parse_options_header(self.headers.get("Content-Type"))
        parser = _PARSERS.get(content_type)
        if parser is None:
            self._form = FormData()
            return self._form

        limits: dict[str, Any] = {
            # Every caller that names no limit passes Starlette's own.
            "max_fields": min(max_fields, MAX_FORM_FIELDS),
            "max_part_size": max_part_size,
        }
        if parser is BoundedMultiPartParser:
            limits["max_files"] = max_files
        try:
            async with aclosing(self.stream()) as stream:
                self._form = await parser(self.headers, stream, **limits).parse()
        except MultiPartException as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message
            ) from exc
        return self._form


class BoundedFormRoute(APIRoute):
    """A route that reads its form through `BoundedFormRequest`."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def handle_bounded(request: Request) -> Response:
            return await handle(BoundedFormRequest(request.scope, request.receive))

        return handle_bounded
