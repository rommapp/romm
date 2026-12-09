import io
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
import sentry_sdk
from fakeredis import FakeRedis
from fastapi import HTTPException
from pytest_mock import MockerFixture, MockType
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.types import Breadcrumb, BreadcrumbHint

from handler import redis_handler
from handler.auth import base_handler
from handler.auth.base_handler import auth_handler
from handler.email_handler import EmailError
from logger.formatter import STDOUT_ONLY
from logger.log_stream_handler import LOG_BUFFER_KEY, LogStreamHandler
from logger.logger import log, stdout_handler


@pytest.fixture(autouse=True)
def redis(mocker: MockerFixture) -> FakeRedis:
    fake = FakeRedis(version=7)
    mocker.patch.object(base_handler, "redis_client", fake)
    return fake


@pytest.fixture
def sent(mocker: MockerFixture) -> MockType:
    mocker.patch.object(base_handler, "EMAIL_ENABLED", True)
    mocker.patch.object(
        base_handler, "get_public_base_url", return_value="https://romm.example.com"
    )
    return mocker.patch.object(base_handler, "send_email")


@pytest.fixture
def logged(mocker: MockerFixture) -> MockType:
    return mocker.patch.object(base_handler, "log")


def _user(email: str | None = "player@example.com") -> MagicMock:
    user = MagicMock(id=7, email=email)
    user.username = "player"
    return user


def _logged_link(logged: MockType) -> bool:
    return any("Reset link:" in str(c.args[0]) for c in logged.info.call_args_list)


def test_emails_a_link_built_from_the_base_url(
    sent: MockType, logged: MockType, redis: FakeRedis
) -> None:
    auth_handler.send_password_reset_link(_user())

    to, subject, text = sent.call_args.args
    assert to == "player@example.com"
    assert subject == "Reset your RomM password"
    assert "https://romm.example.com/reset-password?token=" in text
    assert not _logged_link(logged)
    assert len(redis.keys("reset-jti:*")) == 1


def test_logs_the_link_for_a_user_without_an_address(
    sent: MockType, logged: MockType
) -> None:
    auth_handler.send_password_reset_link(_user(email=None))

    sent.assert_not_called()
    assert _logged_link(logged)


def test_logged_link_stays_out_of_the_log_buffer(
    sent: MockType, logged: MockType
) -> None:
    auth_handler.send_password_reset_link(_user(email=None))

    (call,) = [c for c in logged.info.call_args_list if "Reset link:" in str(c.args[0])]
    assert call.kwargs["extra"] is STDOUT_ONLY


@pytest.fixture
def stdout() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    previous = stdout_handler.setStream(stream)
    yield stream
    stdout_handler.setStream(previous)


@pytest.fixture
def log_stream(redis: FakeRedis, mocker: MockerFixture) -> Iterator[FakeRedis]:
    mocker.patch.object(redis_handler, "redis_client", redis)
    handler = LogStreamHandler()
    log.addHandler(handler)
    yield redis
    log.removeHandler(handler)


@pytest.fixture
def sentry_breadcrumbs() -> Iterator[list[Breadcrumb]]:
    crumbs: list[Breadcrumb] = []

    # This hook doesn't redact, so the crumbs show what Sentry's logging hook reads off the record.
    def keep(crumb: Breadcrumb, hint: BreadcrumbHint) -> Breadcrumb:
        crumbs.append(crumb)
        return crumb

    sentry_sdk.init(
        dsn="https://key@sentry.example.com/1",
        integrations=[LoggingIntegration()],
        default_integrations=False,
        auto_enabling_integrations=False,
        before_breadcrumb=keep,
    )
    yield crumbs
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def test_logged_link_reaches_stdout_only(
    sent: MagicMock,
    stdout: io.StringIO,
    log_stream: FakeRedis,
    sentry_breadcrumbs: list[Breadcrumb],
    mocker: MockerFixture,
) -> None:
    token = "header.payload.signature"
    mocker.patch.object(
        auth_handler, "generate_password_reset_token", return_value=token
    )

    auth_handler.send_password_reset_link(_user(email=None))

    assert f"reset-password?token={token}" in stdout.getvalue()
    assert log_stream.lrange(LOG_BUFFER_KEY, 0, -1) == []
    (crumb,) = [c for c in sentry_breadcrumbs if "Reset link:" in str(c)]
    assert "token=***" in crumb["message"]
    assert token not in str(sentry_breadcrumbs)


def test_an_ordinary_token_stays_redacted_on_stdout(stdout: io.StringIO) -> None:
    log.info("Fetched https://x.test/?token=SECRET")

    assert "token=***" in stdout.getvalue()
    assert "SECRET" not in stdout.getvalue()


def test_logs_the_link_without_a_shareable_base_url(
    sent: MockType, logged: MockType, mocker: MockerFixture
) -> None:
    mocker.patch.object(base_handler, "get_public_base_url", return_value=None)

    auth_handler.send_password_reset_link(_user())

    sent.assert_not_called()
    assert _logged_link(logged)


def test_logs_the_link_when_the_mail_server_refuses(
    sent: MockType, logged: MockType
) -> None:
    sent.side_effect = EmailError("The SMTP server refused the message")

    auth_handler.send_password_reset_link(_user())

    logged.error.assert_called_once()
    assert _logged_link(logged)


def test_a_second_request_within_a_minute_sends_nothing(
    sent: MockType, logged: MockType, redis: FakeRedis
) -> None:
    auth_handler.send_password_reset_link(_user())
    auth_handler.send_password_reset_link(_user())

    sent.assert_called_once()
    assert len(redis.keys("reset-jti:*")) == 1


def test_a_reset_token_is_redeemed_once(
    redis: FakeRedis, mocker: MockerFixture
) -> None:
    from handler.database import db_user_handler

    user = _user()
    mocker.patch.object(db_user_handler, "get_user_by_username", return_value=user)
    # A no-op delete stands in for a second worker checking before the first deletes.
    mocker.patch.object(redis, "delete", return_value=0)
    token = auth_handler.generate_password_reset_token(user)

    assert auth_handler.verify_password_reset_token(token) is user
    with pytest.raises(HTTPException) as exc:
        auth_handler.verify_password_reset_token(token)
    assert exc.value.status_code == 400
