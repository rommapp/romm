import ssl
from typing import Any

import pytest

from config import has_proxy_env
from utils.context import (
    create_httpx_async_client,
    create_httpx_client,
)


class TestProxyAwareHttpClients:
    def test_has_proxy_env_detects_uppercase_proxy_vars(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HTTP_PROXY", "http://proxy.internal:8080")

        assert has_proxy_env() is True

    def test_has_proxy_env_returns_false_without_proxy_vars(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
        ):
            monkeypatch.delenv(var, raising=False)

        assert has_proxy_env() is False

    async def test_create_httpx_clients_use_config_proxy_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("utils.context.has_proxy_env", lambda: True)

        async_client = create_httpx_async_client()
        client = create_httpx_client()

        try:
            assert async_client._trust_env is True
            assert client._trust_env is True
        finally:
            await async_client.aclose()
            client.close()

    async def test_create_httpx_async_client_uses_the_given_ssl_context(self) -> None:
        ssl_context = ssl.create_default_context()

        client = create_httpx_async_client(verify=ssl_context)

        try:
            transport: Any = client._transport
            assert transport._pool._ssl_context is ssl_context
        finally:
            await client.aclose()
