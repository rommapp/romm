from typing import Any, Final

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import DataError, IntegrityError
from starlette.responses import JSONResponse

from exceptions.database_exceptions import UnstorableValueError
from logger.logger import log

# Enough to fix a request by, however many of its values are wrong.
MAX_VALIDATION_ERRORS: Final = 20
_MAX_ERROR_TEXT_LENGTH: Final = 500


def _printable(value: Any) -> Any:
    """The value with every string in it encodable and short."""
    if isinstance(value, str):
        return value[:_MAX_ERROR_TEXT_LENGTH].encode(errors="replace").decode()
    if isinstance(value, dict):
        return {_printable(key): _printable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_printable(item) for item in value]
    return value


async def validation_error_response(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """FastAPI's 422 without the refused input, which can be large or a secret."""
    errors = [
        _printable(
            jsonable_encoder({key: error[key] for key in error if key != "input"})
        )
        for error in exc.errors()[:MAX_VALIDATION_ERRORS]
    ]
    return JSONResponse(
        {"detail": errors}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
    )


async def unstorable_value_response(
    request: Request, exc: UnstorableValueError
) -> JSONResponse:
    log.warning(f"{request.method} {request.url.path} refused: {exc}")
    return JSONResponse(
        {"detail": str(exc)}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
    )


def _log_refusal(request: Request, exc: DataError | IntegrityError) -> None:
    # The driver's message can quote the value, so only the statement is logged.
    log.warning(
        f"{request.method} {request.url.path} refused by the database"
        f" ({type(exc.orig).__name__}): {exc.statement}"
    )


async def unfit_value_response(request: Request, exc: DataError) -> JSONResponse:
    """A value too long or out of range for its column."""
    _log_refusal(request, exc)
    return JSONResponse(
        {"detail": "A value is too long or out of range"},
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


async def conflict_response(request: Request, exc: IntegrityError) -> JSONResponse:
    """A write that clashes with a stored row, such as a second one of the same name."""
    _log_refusal(request, exc)
    return JSONResponse(
        {"detail": "This conflicts with something already stored"},
        status_code=status.HTTP_409_CONFLICT,
    )


def add_error_handlers(app: FastAPI) -> None:
    """Answer the errors a request can cause without a route handling them."""
    app.exception_handler(RequestValidationError)(validation_error_response)
    app.exception_handler(UnstorableValueError)(unstorable_value_response)
    app.exception_handler(DataError)(unfit_value_response)
    app.exception_handler(IntegrityError)(conflict_response)
