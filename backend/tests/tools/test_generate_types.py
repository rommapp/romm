import httpx2
import pytest
from main import app
from tools.generate_types import serve


def test_serves_this_checkouts_schema(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(app.router, "lifespan_context", app.router.lifespan_context)

    with serve(app) as url:
        response = httpx2.get(f"{url}/openapi.json")

    assert response.status_code == 200
    assert response.json() == app.openapi()
