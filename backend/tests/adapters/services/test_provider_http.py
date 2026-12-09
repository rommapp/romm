import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, MagicMock, call

import httpx2
import pytest
from fastapi import HTTPException, status
from tests.adapters.services.scripted_server import status_error

from adapters.services import provider_http
from adapters.services.provider_http import (
    send_request,
    send_with_retries,
    unavailable,
)
from utils.context import ctx_httpx_client, set_context_var


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    sleep = AsyncMock()
    monkeypatch.setattr(provider_http, "asyncio", MagicMock(wraps=asyncio, sleep=sleep))
    return sleep


async def _send(
    *outcomes: object,
    attempts: int = 2,
    rate_limit_attempts: int | None = None,
    backoff: float = 2,
) -> tuple[object, AsyncMock]:
    send = AsyncMock(side_effect=list(outcomes))
    result = await send_with_retries(
        send,
        provider="Test",
        url="u",
        attempts=attempts,
        rate_limit_attempts=rate_limit_attempts,
        backoff=backoff,
    )
    return result, send


def test_unavailable_names_the_provider() -> None:
    exc = unavailable("Test")

    assert exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert exc.detail == "Can't connect to Test, check your internet connection"


async def test_a_first_answer_is_returned() -> None:
    result, send = await _send("ok")

    assert result == "ok"
    assert send.await_count == 1


async def test_a_timeout_is_retried() -> None:
    result, send = await _send(TimeoutError(), "ok")

    assert result == "ok"
    assert send.await_count == 2


async def test_the_last_timeout_is_raised() -> None:
    with pytest.raises(TimeoutError):
        await _send(TimeoutError(), TimeoutError())


async def test_send_request_raises_an_httpx_timeout_as_a_timeout_error() -> None:
    def stall(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("read timed out", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(stall)) as client:
        token = ctx_httpx_client.set(client)
        try:
            with pytest.raises(TimeoutError) as exc:
                await send_request("GET", "https://provider.test/", request_timeout=5)
        finally:
            ctx_httpx_client.reset(token)

    assert isinstance(exc.value.__cause__, httpx2.ReadTimeout)


async def test_send_request_bounds_the_whole_exchange() -> None:
    async def trickle(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(1)
        return httpx2.Response(200)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(trickle)) as client:
        async with set_context_var(ctx_httpx_client, client):
            with pytest.raises(TimeoutError):
                await send_request(
                    "GET", "https://provider.test/", request_timeout=0.05
                )


async def test_send_request_follows_redirects() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/old":
            return httpx2.Response(301, headers={"Location": "/new"})
        return httpx2.Response(200, text=request.url.path)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        async with set_context_var(ctx_httpx_client, client):
            res = await send_request(
                "GET", "https://provider.test/old", request_timeout=5
            )

    assert (res.status_code, res.text) == (200, "/new")


async def test_send_request_uses_the_shared_client() -> None:
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(204)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        async with set_context_var(ctx_httpx_client, client):
            res = await send_request(
                "POST", "https://provider.test/x", request_timeout=5, content=b"body"
            )

    assert res.status_code == 204
    assert [(r.method, str(r.url), r.content) for r in seen] == [
        ("POST", "https://provider.test/x", b"body")
    ]
    assert seen[0].headers["user-agent"].startswith("RomM/")


async def _send_through_dropping_server(
    method: str, drops: int
) -> tuple[httpx2.Response | Exception, int]:
    sent = 0

    def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal sent
        sent += 1
        if sent <= drops:
            raise httpx2.RemoteProtocolError("Server disconnected", request=request)
        return httpx2.Response(200)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        token = ctx_httpx_client.set(client)
        try:
            result: httpx2.Response | Exception = await send_request(
                method, "https://provider.test/x", request_timeout=5
            )
        except httpx2.RemoteProtocolError as exc:
            result = exc
        finally:
            ctx_httpx_client.reset(token)
    return result, sent


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_send_request_resends_once_when_the_connection_drops(method: str) -> None:
    result, sent = await _send_through_dropping_server(method, drops=1)

    assert isinstance(result, httpx2.Response)
    assert (result.status_code, sent) == (200, 2)


async def test_send_request_raises_a_second_dropped_connection() -> None:
    result, sent = await _send_through_dropping_server("GET", drops=2)

    assert isinstance(result, httpx2.RemoteProtocolError)
    assert sent == 2


async def test_send_request_never_resends_a_post() -> None:
    result, sent = await _send_through_dropping_server("POST", drops=1)

    assert isinstance(result, httpx2.RemoteProtocolError)
    assert sent == 1


async def test_a_rate_limit_backs_off_before_retrying(no_backoff: AsyncMock) -> None:
    result, _ = await _send(status_error(429), "ok", backoff=5)

    assert result == "ok"
    no_backoff.assert_awaited_once_with(5)


async def test_each_rate_limit_doubles_the_backoff(no_backoff: AsyncMock) -> None:
    result, _ = await _send(
        status_error(429), status_error(429), status_error(429), "ok", attempts=4
    )

    assert result == "ok"
    assert no_backoff.await_args_list == [call(2), call(4), call(8)]


@pytest.mark.parametrize(
    ("retry_after", "delay"),
    [("7", 7), ("0", 0), ("3600", provider_http.MAX_RETRY_AFTER_SECONDS)],
    ids=["seconds", "now", "capped"],
)
async def test_a_rate_limit_waits_for_retry_after(
    no_backoff: AsyncMock, retry_after: str, delay: float
) -> None:
    await _send(status_error(429, {"Retry-After": retry_after}), "ok")

    no_backoff.assert_awaited_once_with(delay)


@pytest.mark.parametrize(
    ("offset", "low", "high"), [(30, 25, 30), (-30, 0, 0)], ids=["future", "past"]
)
async def test_a_rate_limit_waits_for_a_retry_after_date(
    no_backoff: AsyncMock, offset: int, low: float, high: float
) -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=offset), usegmt=True)

    await _send(status_error(429, {"Retry-After": when}), "ok")

    [delay] = [c.args[0] for c in no_backoff.await_args_list]
    assert low <= delay <= high


async def test_zero_rate_limit_attempts_do_not_retry_a_rate_limit() -> None:
    with pytest.raises(httpx2.HTTPStatusError):
        await _send(status_error(429), "ok", rate_limit_attempts=0)


@pytest.mark.parametrize("retry_after", ["soon", "-1"])
async def test_an_unreadable_retry_after_falls_back_to_the_backoff(
    no_backoff: AsyncMock, retry_after: str
) -> None:
    await _send(status_error(429, {"Retry-After": retry_after}), "ok", backoff=5)

    no_backoff.assert_awaited_once_with(5)


async def test_rate_limits_get_their_own_attempts() -> None:
    result, send = await _send(
        status_error(429),
        status_error(429),
        status_error(429),
        "ok",
        rate_limit_attempts=4,
    )

    assert result == "ok"
    assert send.await_count == 4


async def test_timeouts_leave_rate_limits_their_whole_budget(
    no_backoff: AsyncMock,
) -> None:
    result, send = await _send(
        TimeoutError(),
        status_error(429),
        status_error(429),
        "ok",
        rate_limit_attempts=3,
    )

    assert result == "ok"
    assert send.await_count == 4
    assert no_backoff.await_args_list == [call(2), call(4)]


async def test_rate_limits_leave_timeouts_their_whole_budget() -> None:
    result, _ = await _send(
        status_error(429), TimeoutError(), "ok", attempts=2, rate_limit_attempts=2
    )

    assert result == "ok"


async def test_on_rate_limit_hears_each_wait() -> None:
    heard = MagicMock()
    send = AsyncMock(side_effect=[status_error(429), status_error(429), "ok"])

    await send_with_retries(
        send,
        provider="Test",
        url="u",
        rate_limit_attempts=3,
        backoff=0,
        on_rate_limit=heard,
    )

    assert heard.call_args_list == [call(0), call(0)]


async def test_rate_limit_attempts_leave_timeouts_their_own_budget() -> None:
    with pytest.raises(TimeoutError):
        await _send(
            TimeoutError(), TimeoutError(), "ok", attempts=2, rate_limit_attempts=4
        )


async def test_the_last_rate_limit_is_raised() -> None:
    with pytest.raises(httpx2.HTTPStatusError) as exc:
        await _send(status_error(429), status_error(429), status_error(429), attempts=3)

    assert exc.value.response.status_code == 429


async def test_a_lost_connection_is_unavailable_at_once() -> None:
    send = AsyncMock(side_effect=httpx2.ConnectError("refused"))

    with pytest.raises(HTTPException) as exc:
        await send_with_retries(send, provider="Test", url="u")

    assert exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert send.await_count == 1


async def test_a_redirect_loop_is_unavailable_at_once() -> None:
    send = AsyncMock(side_effect=httpx2.TooManyRedirects("Exceeded maximum"))

    with pytest.raises(HTTPException) as exc:
        await send_with_retries(send, provider="Test", url="u")

    assert exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert send.await_count == 1


async def test_an_error_status_is_raised_without_a_retry() -> None:
    send = AsyncMock(side_effect=status_error(500))

    with pytest.raises(httpx2.HTTPStatusError):
        await send_with_retries(send, provider="Test", url="u")

    assert send.await_count == 1


@pytest.mark.parametrize("retry", [True, False])
async def test_retry_on_status_decides_another_attempt(retry: bool) -> None:
    decide = AsyncMock(return_value=retry)
    send = AsyncMock(side_effect=[status_error(401), "ok"])

    if retry:
        assert (
            await send_with_retries(
                send, provider="Test", url="u", retry_on_status=decide
            )
            == "ok"
        )
    else:
        with pytest.raises(httpx2.HTTPStatusError):
            await send_with_retries(
                send, provider="Test", url="u", retry_on_status=decide
            )

    await_args = decide.await_args
    assert await_args is not None
    assert await_args.args[0].response.status_code == 401


async def test_no_attempt_is_refused() -> None:
    with pytest.raises(ValueError):
        await send_with_retries(AsyncMock(), provider="Test", url="u", attempts=0)
