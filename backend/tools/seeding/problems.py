import re
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DOCS = (
    "https://github.com/rommapp/romm/blob/master/DEVELOPER_SETUP.md"
    "#seeding-a-test-library"
)
CODES = {
    "bad-option": "A flag or its value is not valid",
    "cannot-connect": "The database did not accept the connection, or dropped it",
    "old-schema": "The database does not have the tables this code expects",
    "folder": "A folder for seeded files cannot be written",
    "already-seeded": "This database already holds the library this seed makes",
    "database-error": "The database rejected a statement",
    "unexpected": "The seeder hit an error it does not know",
}
URL_PASSWORD = re.compile(r"(://[^/\s:@]+:)[^/\s@]+(@)")


class SeedError(Exception):
    def __init__(self, code: str, what: str, fix: str) -> None:
        super().__init__(message(code, what, fix))


def message(code: str, what: str, fix: str) -> str:
    if code not in CODES:
        raise KeyError(code)
    return f"[{code}] {what.rstrip('.')}\n  Next: {fix}\n  Docs: {DOCS}"


@contextmanager
def step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        exc.add_note(name)
        raise


def reason(exc: BaseException) -> str:
    cause = getattr(exc, "orig", None) or exc
    first = str(cause).strip().partition("\n")[0] or type(cause).__name__
    return URL_PASSWORD.sub(r"\1***\2", first)


def while_doing(exc: BaseException) -> str:
    steps = getattr(exc, "__notes__", [])
    return f" while {', '.join(reversed(steps))}" if steps else ""


def origin(exc: BaseException) -> str:
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}"
