"""Validation of the payloads clients send with their Socket.IO events."""

from typing import Annotated, Any, Final

from pydantic import Field, TypeAdapter, ValidationError

MAX_SOCKET_TEXT_LENGTH: Final = 255

# Validating it also refuses a lone surrogate, which no JSON response can carry.
SocketText = Annotated[
    str, Field(max_length=MAX_SOCKET_TEXT_LENGTH, coerce_numbers_to_str=True)
]


def parse_payload[T](adapter: TypeAdapter[T], data: Any) -> T | None:
    """The payload with its fields checked, or None when one is malformed."""
    try:
        return adapter.validate_python(data)
    except ValidationError:
        return None
