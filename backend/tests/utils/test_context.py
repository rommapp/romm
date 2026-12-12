import ssl
from typing import Any

from config import has_proxy_env
from utils import get_version
from utils.context import (
    create_httpx_async_client,
    create_httpx_client,
)


class TestProxyAwareHttpClients:
    def test_has_proxy_env_detects_uppercase_proxy_vars(self, monkeypatch):
        monkeypatch.setenv("HTTP_PROXY", "http://proxy.internal:8080")

        assert has_proxy_env() is True

    def test_has_proxy_env_returns_false_without_proxy_vars(self, monkeypatch):
        for var in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
        ):
            monkeypatch.delenv(var, raising=False)

        assert has_proxy_env() is False

    async def test_create_httpx_clients_use_config_proxy_env(self, monkeypatch):
        monkeypatch.setattr("utils.context.has_proxy_env", lambda: True)

        async_client = create_httpx_async_client()
        client = create_httpx_client()

        try:
            assert async_client._trust_env is True
            assert client._trust_env is True
        finally:
            await async_client.aclose()
            client.close()

    async def test_create_httpx_async_client_uses_the_given_ssl_context(self):
        ssl_context = ssl.create_default_context()

        client = create_httpx_async_client(verify=ssl_context)

        try:
            transport: Any = client._transport
            assert transport._pool._ssl_context is ssl_context
        finally:
            await client.aclose()


class TestHttpClientUserAgent:
    async def test_clients_name_romm_to_every_server(self) -> None:
        async_client = create_httpx_async_client()
        client = create_httpx_client()

        try:
            assert async_client.headers["user-agent"] == f"RomM/{get_version()}"
            assert client.headers["user-agent"] == f"RomM/{get_version()}"
        finally:
            await async_client.aclose()
            client.close()

    async def test_a_request_with_other_headers_keeps_the_default(self) -> None:
        async_client = create_httpx_async_client()

        try:
            request = async_client.build_request(
                "GET", "https://example.com", headers={"Accept": "text/html"}
            )
            assert request.headers["user-agent"] == f"RomM/{get_version()}"
            assert request.headers["accept"] == "text/html"
        finally:
            await async_client.aclose()

    async def test_a_request_user_agent_overrides_the_default(self) -> None:
        async_client = create_httpx_async_client()

        try:
            request = async_client.build_request(
                "GET", "https://example.com", headers={"User-Agent": "Custom/1"}
            )
            assert request.headers["user-agent"] == "Custom/1"
        finally:
            await async_client.aclose()
