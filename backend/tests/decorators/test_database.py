from collections.abc import Iterator

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from decorators.database import DATABASE_ERROR_DETAIL, INJECTED_SESSION, begin_session
from handler.database.base_handler import sync_session


@begin_session
def _yield_session(session: Session = INJECTED_SESSION) -> Iterator[Session]:
    yield session


def test_generator_holds_its_session_until_exhausted():
    sessions = _yield_session()
    session = next(sessions)
    assert session.in_transaction()

    assert next(sessions, None) is None
    assert not session.in_transaction()


def test_generator_reuses_a_caller_session():
    with sync_session.begin() as session:
        assert next(_yield_session(session=session)) is session


@begin_session
def _query_a_missing_table(session: Session = INJECTED_SESSION) -> None:
    session.execute(text("SELECT secret_column FROM no_such_table"))


def test_a_failed_statement_stays_out_of_the_response():
    with pytest.raises(HTTPException) as error:
        _query_a_missing_table()

    assert error.value.status_code == 500
    assert error.value.detail == DATABASE_ERROR_DETAIL
