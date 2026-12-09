import smtplib
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

import config
from handler.email_handler import EmailError, build_message, send_email


@pytest.fixture
def smtp_settings(mocker: MockerFixture) -> Callable[..., None]:
    def configure(security: str = "starttls", username: str = "romm") -> None:
        for name, value in {
            "EMAIL_ENABLED": True,
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": 587,
            "SMTP_FROM": "romm@example.com",
            "SMTP_USERNAME": username,
            "SMTP_PASSWORD": "hunter2",
            "SMTP_SECURITY": security,
        }.items():
            mocker.patch.object(config, name, value)

    return configure


def test_a_subject_is_kept_to_one_line(smtp_settings: Callable[..., None]) -> None:
    smtp_settings()

    message = build_message("a@example.com", "Scan\r\nfailed", "body")

    assert message["Subject"] == "Scan failed"
    assert message["From"] == "romm@example.com"


@pytest.mark.parametrize(
    "security,client,starttls",
    [("starttls", "SMTP", True), ("none", "SMTP", False), ("tls", "SMTP_SSL", False)],
)
def test_speaks_the_configured_security(
    mocker: MockerFixture,
    smtp_settings: Callable[..., None],
    security: str,
    client: str,
    starttls: bool,
) -> None:
    smtp_settings(security=security)
    server = MagicMock()
    connect = mocker.patch.object(smtplib, client, return_value=server)

    send_email("a@example.com", "Hi", "There")

    connect.assert_called_once()
    assert server.starttls.called is starttls
    server.login.assert_called_once_with("romm", "hunter2")
    server.send_message.assert_called_once()


def test_logs_in_only_with_a_username(
    mocker: MockerFixture, smtp_settings: Callable[..., None]
) -> None:
    smtp_settings(username="")
    server = MagicMock()
    mocker.patch.object(smtplib, "SMTP", return_value=server)

    send_email("a@example.com", "Hi", "There")

    server.login.assert_not_called()


def test_a_refused_message_is_an_email_error(
    mocker: MockerFixture, smtp_settings: Callable[..., None]
) -> None:
    smtp_settings()
    mocker.patch.object(smtplib, "SMTP", side_effect=ConnectionRefusedError("refused"))

    with pytest.raises(EmailError, match="refused"):
        send_email("a@example.com", "Hi", "There")


def test_nothing_goes_out_without_a_server(mocker: MockerFixture) -> None:
    mocker.patch.object(config, "EMAIL_ENABLED", False)

    with pytest.raises(EmailError, match="isn't set up"):
        send_email("a@example.com", "Hi", "There")


def test_an_unknown_security_is_refused_not_sent_in_the_clear(
    mocker: MockerFixture, smtp_settings: Callable[..., None]
) -> None:
    smtp_settings(security="ssl")
    connect = mocker.patch.object(smtplib, "SMTP")

    with pytest.raises(EmailError, match="SMTP_SECURITY is 'ssl'"):
        send_email("a@example.com", "Hi", "There")

    connect.assert_not_called()
