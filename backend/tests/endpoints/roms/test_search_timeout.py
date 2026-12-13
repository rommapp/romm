from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import endpoints.roms as roms_endpoints
from handler.database import db_rom_handler
from handler.database.base_handler import statement_timeout

# MariaDB's error for a statement stopped by max_statement_time.
STATEMENT_TIMEOUT_ERROR = OperationalError(
    "SELECT", {}, Exception(1969, "Query execution was interrupted")
)


@pytest.mark.parametrize(
    ("search_term", "expected"),
    [("zelda", roms_endpoints.SEARCH_STATEMENT_TIMEOUT_SECONDS), (None, None)],
)
def test_only_a_search_bounds_its_queries(
    client: TestClient, access_token: str, search_term: str | None, expected: int | None
):
    limits: list[float | None] = []

    @contextmanager
    def recording(seconds: float | None) -> Iterator[None]:
        limits.append(seconds)
        with statement_timeout(seconds):
            yield

    with patch.object(roms_endpoints, "statement_timeout", recording):
        response = client.get(
            "/api/roms",
            params={"search_term": search_term} if search_term else {},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == status.HTTP_200_OK
    assert limits == [expected]


def test_a_search_past_its_time_limit_answers_503(
    client: TestClient, access_token: str
):
    with patch.object(
        db_rom_handler, "get_gallery_index", side_effect=STATEMENT_TIMEOUT_ERROR
    ):
        response = client.get(
            "/api/roms",
            params={"search_term": "zelda"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "took too long" in response.json()["detail"]


def test_other_database_errors_are_not_reported_as_a_timeout(
    client: TestClient, access_token: str
):
    other = OperationalError("SELECT", {}, Exception(2013, "Lost connection"))

    with (
        patch.object(db_rom_handler, "get_gallery_index", side_effect=other),
        pytest.raises(OperationalError),
    ):
        client.get(
            "/api/roms",
            params={"search_term": "zelda"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
