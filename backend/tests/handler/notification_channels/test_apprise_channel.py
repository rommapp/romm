import logging
from collections.abc import Callable
from typing import Any

import pytest
from apprise import Apprise, NotifyFormat, NotifyType
from pytest_mock import MockerFixture

from handler.notification_channels import apprise_channel
from handler.notification_channels.apprise_channel import (
    AppriseError,
    FieldValue,
    build_url,
    checked_fields,
    describe,
    fields_from_url,
    find_service,
    merge_fields,
    send,
    services,
    split_fields,
)
from handler.notification_channels.messages import OutboundMessage
from handler.notification_channels.webhook import ERROR_DETAIL_CHARS
from models.notification import NotificationLevel

from .fixtures import make_notification

NotifyCalls = list[tuple[Apprise, dict[str, Any]]]
NotifyInstaller = Callable[..., NotifyCalls]

_DISCORD = {"webhook_id": "1234567890", "webhook_token": "abcdefghijklmnop"}
_JSON = {"host": "hooks.example.com", "path": "romm"}
_SENDGRID = {"apikey": "abc123", "from_email": "romm@example.com"}


def _message(**overrides: Any) -> OutboundMessage:
    fields: dict[str, Any] = {
        "notification": make_notification(),
        "title": "Maintenance tonight",
        "body": "RomM restarts at 23:00",
        "url": "https://romm.example.com/platforms",
    }
    return OutboundMessage(**{**fields, **overrides})


def _keys(service_id: str, advanced: bool = False) -> list[str]:
    return [f.key for f in find_service(service_id).fields if f.advanced is advanced]


class TestCatalog:
    def test_lists_what_apprise_reaches_but_nothing_local(self) -> None:
        ids = [service.id for service in services()]

        assert {"discord", "ntfy", "tgram", "json"} <= set(ids)
        # Local schemas, and FCM whose key file Apprise opens itself.
        assert not {"syslog", "fcm"} & set(ids)
        names = [service.name.lower() for service in services()]
        assert names == sorted(names)

    def test_requires_only_what_every_template_needs(self) -> None:
        discord = find_service("discord")
        slack = find_service("slack")

        assert [f.key for f in discord.fields if f.required] == [
            "webhook_id",
            "webhook_token",
        ]
        # A bot token or three webhook tokens: neither is needed by both.
        assert not any(f.required for f in slack.fields)

    def test_a_list_stands_in_for_its_singular_tokens(self) -> None:
        targets = find_service("ntfy").field("targets")

        assert "topic" not in _keys("ntfy")
        assert targets is not None
        assert (targets.type, targets.required) == ("list", True)

    @pytest.mark.parametrize(
        "service,key",
        [("sendgrid", "from_email"), ("ses", "from_email"), ("resend", "from_addr")],
    )
    def test_offers_an_email_address(self, service: str, key: str) -> None:
        field = find_service(service).field(key)

        assert field is not None
        assert (field.type, field.required) == ("email", True)

    def test_offers_the_schema_only_when_there_is_a_choice(self) -> None:
        schema = find_service("ntfy").field("schema")

        assert schema is not None
        assert (schema.values, schema.default) == (("ntfy", "ntfys"), "ntfys")
        assert find_service("discord").field("schema") is None

    def test_leaves_out_options_romm_sets_or_that_read_files(self) -> None:
        options = _keys("discord", advanced=True)

        assert "ping" in options
        assert not {"template", "cto", "rto", "retry", "redirect", "url"} & set(options)

    def test_json_takes_a_path_after_its_host(self) -> None:
        assert "path" in _keys("json")

    @pytest.mark.parametrize(
        "service,url_fields",
        [
            ("discord", ("webhook_id", "webhook_token")),
            (
                "ntfy",
                ("schema", "host", "port", "user", "password", "token", "targets"),
            ),
            ("pover", ()),
            ("matrix", ()),
        ],
    )
    def test_knows_what_a_services_own_url_fills_in(
        self, service: str, url_fields: tuple[str, ...]
    ) -> None:
        assert find_service(service).url_fields == url_fields

    def test_points_at_the_setup_guide_on_apprises_wiki(self) -> None:
        assert find_service("discord").setup_url == (
            "https://github.com/caronc/apprise/wiki/Notify_discord"
        )

    @pytest.mark.parametrize(
        "service,key", [("mastodon", "token"), ("rocket", "webhook"), ("json", "path")]
    )
    def test_treats_credentials_as_secrets_even_unflagged(
        self, service: str, key: str
    ) -> None:
        field = find_service(service).field(key)

        assert field is not None
        assert field.private


class TestBuildUrl:
    @pytest.mark.parametrize(
        "service,fields,url",
        [
            ("discord", _DISCORD, "discord://1234567890/abcdefghijklmnop"),
            (
                "discord",
                {**_DISCORD, "botname": "RomM", "image": True, "ping": ["@here"]},
                "discord://RomM@1234567890/abcdefghijklmnop?image=yes&ping=%40here",
            ),
            ("ntfy", {"targets": ["romm"]}, "ntfys://romm"),
            (
                "ntfy",
                {"host": "ntfy.example.com", "targets": ["romm"], "token": "tk_1"},
                "ntfys://tk_1@ntfy.example.com/romm",
            ),
            (
                "ntfy",
                {
                    "schema": "ntfy",
                    "host": "192.168.1.5",
                    "port": 8080,
                    "user": "me",
                    "password": "p@ss/word",
                    "targets": ["a", "b"],
                },
                "ntfy://me:p%40ss%2Fword@192.168.1.5:8080/a/b",
            ),
            (
                "gotify",
                {"host": "push.example.com", "path": "gotify", "token": "abc"},
                "gotifys://push.example.com/gotify/abc",
            ),
            (
                "json",
                {"host": "hooks.example.com", "path": "/api/romm"},
                "jsons://hooks.example.com/api/romm",
            ),
            (
                "sendgrid",
                {**_SENDGRID, "targets": ["me@example.com"]},
                "sendgrid://abc123:romm@example.com/me%40example.com",
            ),
            (
                "ses",
                {
                    "from_email": "romm@example.com",
                    "access_key_id": "AKID",
                    "secret_access_key": "s3cr3t",
                    "region": "us-east-1",
                },
                "ses://romm@example.com/AKID/s3cr3t/us-east-1",
            ),
        ],
    )
    def test_fills_in_the_template_the_fields_make_up(
        self, service: str, fields: dict[str, FieldValue], url: str
    ) -> None:
        assert build_url(find_service(service), fields) == url
        checked_fields(service, fields)

    def test_says_what_is_missing(self) -> None:
        with pytest.raises(ValueError, match="^Discord needs Webhook Token$"):
            build_url(find_service("discord"), {"webhook_id": "1234567890"})

    def test_refuses_fields_no_template_takes_together(self) -> None:
        fields: dict[str, FieldValue] = {
            "host": "h.example.com",
            "targets": ["a"],
            "user": "u",
            "token": "t",
        }

        with pytest.raises(ValueError, match="can't take these fields together"):
            build_url(find_service("ntfy"), {**fields, "password": "p"})

    @pytest.mark.parametrize(
        "host", ["example.com/hook?x=1", "{port}.example.com", "example.com:8080"]
    )
    def test_a_host_is_only_a_host(self, host: str) -> None:
        with pytest.raises(ValueError, match="isn't a hostname"):
            build_url(find_service("json"), {"host": host, "port": 80})

    @pytest.mark.parametrize("host", ["ntfy.example.com", "192.168.1.5", "[::1]"])
    def test_takes_names_and_addresses_as_hosts(self, host: str) -> None:
        assert build_url(
            find_service("ntfy"), {"host": host, "targets": ["romm"]}
        ).startswith(f"ntfys://{host}/")

    def test_ignores_fields_the_form_never_offered(self) -> None:
        url = build_url(
            find_service("discord"), {**_DISCORD, "template": "/etc/passwd"}
        )

        assert "template" not in url

    @pytest.mark.parametrize("service", ["syslog", "fcm", "nowhere"])
    def test_knows_only_the_services_it_lists(self, service: str) -> None:
        with pytest.raises(ValueError, match="no such service"):
            find_service(service)


class TestFields:
    def test_describes_the_service_and_hides_its_token(self) -> None:
        assert describe("discord", _DISCORD) == ("Discord", "discord://1...0/a...p/")

    def test_describes_fields_it_can_no_longer_use_as_nothing(self) -> None:
        assert describe("discord", {}) == (None, "")

    def test_hides_secrets_apprise_would_show(self) -> None:
        _, target = describe("json", {"host": "hooks.example.com", "path": "t0ken"})

        assert target == "jsons://hooks.example.com/****"

    def test_hands_the_form_what_isnt_secret_and_names_the_secrets(self) -> None:
        assert split_fields("discord", {**_DISCORD, "botname": "RomM"}) == (
            {"botname": "RomM"},
            ["webhook_id", "webhook_token"],
        )

    def test_check_keeps_only_the_fields_the_service_takes(self) -> None:
        assert (
            checked_fields("discord", {**_DISCORD, "junk": "x", "botname": ""})
            == _DISCORD
        )

    def test_a_refusal_hides_the_secret_it_quotes(self) -> None:
        with pytest.raises(ValueError, match=r"Token \(\*\*\*\*\)"):
            checked_fields("slack", {"access_token": "nope-abc"})


class TestFieldsFromUrl:
    @pytest.mark.parametrize(
        "url,service,fields",
        [
            (
                "https://discord.com/api/webhooks/1234567890/abcdefghijklmnop",
                "discord",
                _DISCORD,
            ),
            (
                "discord://RomM@1234567890/abcdefghijklmnop?image=yes&cto=99",
                "discord",
                {"botname": "RomM", **_DISCORD, "image": True},
            ),
            (
                "ntfy://me:p%40ss@192.168.1.5:8080/a/b",
                "ntfy",
                {
                    "schema": "ntfy",
                    "user": "me",
                    "password": "p@ss",
                    "host": "192.168.1.5",
                    "port": 8080,
                    "targets": ["a", "b"],
                },
            ),
            (
                "jsons://hooks.example.com/api/romm",
                "json",
                {"host": "hooks.example.com", "path": "api/romm"},
            ),
            (
                "sendgrid://abc123:romm@example.com/me%40example.com",
                "sendgrid",
                {**_SENDGRID, "targets": ["me@example.com"]},
            ),
        ],
    )
    def test_reads_a_url_back_into_its_service_and_fields(
        self, url: str, service: str, fields: dict[str, FieldValue]
    ) -> None:
        found, read = fields_from_url(url)

        assert (found.id, read) == (service, fields)
        checked_fields(service, read)

    @pytest.mark.parametrize(
        "service,fields",
        [
            ("sendgrid", {**_SENDGRID, "targets": ["me@example.com"]}),
            ("brevo", _SENDGRID),
            ("postmark", _SENDGRID),
            ("mailersend", _SENDGRID),
            ("resend", {"apikey": "abc123", "from_addr": "romm@example.com"}),
            (
                "ses",
                {
                    "from_email": "romm@example.com",
                    "access_key_id": "AKID",
                    "secret_access_key": "s3cr3t",
                    "region": "us-east-1",
                },
            ),
            (
                "octopush",
                {
                    "api_login": "romm@example.com",
                    "api_key": "k3y",
                    "targets": ["+15551234567"],
                },
            ),
            (
                "twist",
                {"password": "pw", "email": "romm@example.com", "targets": ["#romm"]},
            ),
            (
                "voipms",
                {
                    "password": "pw",
                    "email": "romm@example.com",
                    "from_phone": "15551234567",
                    "targets": ["15557654321"],
                },
            ),
        ],
    )
    def test_reads_back_the_url_an_email_field_makes(
        self, service: str, fields: dict[str, FieldValue]
    ) -> None:
        found, read = fields_from_url(build_url(find_service(service), fields))

        assert (found.id, read) == (service, checked_fields(service, fields))

    @pytest.mark.parametrize(
        "url,reason",
        [
            ("syslog://", "doesn't offer"),
            ("FCM://project/device", "doesn't offer"),
            ("fcm://project/device", "doesn't offer|can't read"),
            (
                "discord://1234567890/abcdefghijklmnop?template=/etc/passwd",
                "local files",
            ),
            ("nowhere://romm", "can't read"),
            ("https://discord.com/api/webhooks/1 2", "without spaces"),
        ],
    )
    def test_says_why_it_cant_read_a_url(self, url: str, reason: str) -> None:
        with pytest.raises(ValueError, match=reason):
            fields_from_url(url)


class TestMergeFields:
    _NTFY: dict[str, FieldValue] = {
        "host": "ntfy.example.com",
        "targets": ["romm"],
        "token": "tk_1",
    }

    def test_a_secret_left_out_stays(self) -> None:
        merged = merge_fields("discord", _DISCORD, {"webhook_id": "1234567890"})

        assert merged == _DISCORD

    def test_an_empty_secret_goes(self) -> None:
        given: dict[str, FieldValue] = {
            **self._NTFY,
            "token": "",
            "user": "me",
            "password": "pw",
        }

        assert merge_fields("ntfy", self._NTFY, given) == {
            "host": "ntfy.example.com",
            "targets": ["romm"],
            "user": "me",
            "password": "pw",
        }

    @pytest.mark.parametrize(
        "change",
        [{"host": "elsewhere.example.com"}, {"port": 8443}, {"schema": "ntfy"}],
    )
    def test_a_kept_secret_does_not_follow_the_channel_elsewhere(
        self, change: dict[str, int] | dict[str, str]
    ) -> None:
        given: dict[str, FieldValue] = {
            "host": "ntfy.example.com",
            "targets": ["romm"],
            **change,
        }

        with pytest.raises(ValueError, match="Enter Token again"):
            merge_fields("ntfy", self._NTFY, given)

    def test_a_secret_given_again_goes_to_the_new_address(self) -> None:
        given: dict[str, FieldValue] = {
            "host": "elsewhere.example.com",
            "targets": ["romm"],
            "token": "tk_2",
        }

        assert merge_fields("ntfy", self._NTFY, given) == given


class TestSend:
    @pytest.fixture
    def notify(self, mocker: MockerFixture) -> NotifyInstaller:
        """Stands in for Apprise's notify; keeps what it got and returns `result`."""
        calls: NotifyCalls = []

        def install(result: bool = True, log: Any = None) -> NotifyCalls:
            def fake(self: Apprise, **kwargs: Any) -> bool:
                calls.append((self, kwargs))
                if log:
                    log()
                return result

            mocker.patch.object(Apprise, "notify", fake)
            return calls

        return install

    def test_sends_the_title_body_and_link(self, notify: NotifyInstaller) -> None:
        calls = notify()

        send("json", _JSON, _message())

        [(_, kwargs)] = calls
        assert kwargs == {
            "title": "Maintenance tonight",
            "body": "RomM restarts at 23:00\n\nhttps://romm.example.com/platforms",
            "notify_type": NotifyType.INFO,
            "body_format": NotifyFormat.TEXT,
        }

    def test_mentions_ping_nobody(self, notify: NotifyInstaller) -> None:
        calls = notify()

        send("json", _JSON, _message(title="@everyone look", body="<@123> and @here"))

        [(_, kwargs)] = calls
        assert kwargs["title"] == "@\u200beveryone look"
        assert kwargs["body"].startswith("<\u200b@123> and @\u200bhere")

    def test_a_title_alone_is_also_the_body(self, notify: NotifyInstaller) -> None:
        calls = notify()

        send("json", _JSON, _message(body=None, url=None))

        [(_, kwargs)] = calls
        assert kwargs["body"] == "Maintenance tonight"

    @pytest.mark.parametrize(
        "level,notify_type",
        [
            (NotificationLevel.INFO, NotifyType.INFO),
            (NotificationLevel.SUCCESS, NotifyType.SUCCESS),
            (NotificationLevel.WARNING, NotifyType.WARNING),
            (NotificationLevel.ERROR, NotifyType.FAILURE),
        ],
    )
    def test_carries_the_level(
        self, notify: NotifyInstaller, level: NotificationLevel, notify_type: NotifyType
    ) -> None:
        calls = notify()

        send("json", _JSON, _message(notification=make_notification(level=level)))

        [(_, kwargs)] = calls
        assert kwargs["notify_type"] == notify_type

    def test_sends_as_romm_with_its_icon(self, notify: NotifyInstaller) -> None:
        calls = notify()

        send("discord", _DISCORD, _message())

        [(apprise, _)] = calls
        plugin = apprise[0]
        assert plugin.app_id == "RomM"
        assert plugin.image_url(NotifyType.INFO) == apprise_channel.ROMM_ICON_URL

    def test_holds_a_service_to_its_own_limits(self, notify: NotifyInstaller) -> None:
        calls = notify()

        # Apprise gives email 15 seconds to connect.
        send("mailto", {"host": "smtp.example.com", "user": "me"}, _message())

        [(apprise, _)] = calls
        plugin = apprise[0]
        assert plugin.socket_connect_timeout == apprise_channel.CONNECT_TIMEOUT_SECONDS
        assert (plugin.retry, plugin.redirects) == (0, False)

    def test_a_refusal_says_what_apprise_warned_and_the_start_of_the_reply(
        self, notify: NotifyInstaller
    ) -> None:
        reply = b'{"message": "Invalid Form Body", "code": 50035}' + b"x" * 500

        def log() -> None:
            logger = logging.getLogger("apprise")
            logger.warning("Failed to send Discord notification: error=400.")
            logger.debug("Response Details:\r\n%r", reply)
            logger.debug("Sent nothing else worth keeping")

        notify(result=False, log=log)

        with pytest.raises(AppriseError) as caught:
            send("json", _JSON, _message())

        warning, answered = str(caught.value).split(" Reply: ")
        assert warning == "Failed to send Discord notification: error=400."
        assert answered.startswith('{"message": "Invalid Form Body", "code": 50035}')
        assert len(answered) == ERROR_DETAIL_CHARS

    def test_an_empty_reply_adds_nothing(self, notify: NotifyInstaller) -> None:
        def log() -> None:
            logger = logging.getLogger("apprise")
            logger.warning("Failed to send JSON POST notification: error=500.")
            logger.debug("Response Details:\r\n%r", b"")

        notify(result=False, log=log)

        with pytest.raises(AppriseError, match=r"error=500\.$"):
            send("json", _JSON, _message())

    def test_a_warning_outside_a_send_goes_to_the_server_log(
        self, mocker: MockerFixture
    ) -> None:
        server_log = mocker.patch.object(apprise_channel, "log")

        logging.getLogger("apprise").warning("A plugin failed to load")

        server_log.warning.assert_called_once_with("Apprise: A plugin failed to load")

    def test_keeps_no_warning_logged_outside_a_send(
        self, notify: NotifyInstaller, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(apprise_channel, "log")
        logging.getLogger("apprise").warning("Something from another send")
        notify(result=False)

        with pytest.raises(AppriseError, match="^JSON did not take the notification$"):
            send("json", _JSON, _message())

    def test_an_unreachable_service_is_an_apprise_error(self) -> None:
        with pytest.raises(AppriseError, match="Connection error"):
            send(
                "json",
                {"schema": "json", "host": "127.0.0.1", "port": 1},
                _message(),
            )
