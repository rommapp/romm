from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture, MockType

from handler.database import db_notification_channel_handler
from handler.notification_channels import apprise_channel, delivery, webhook
from handler.notification_channels.apprise_channel import AppriseError
from handler.notification_channels.config import seal_config
from handler.notification_channels.delivery import (
    deliver_to_channel,
    enqueue_channel_deliveries,
    forwards,
    sample_message,
    send_to_channel,
)
from handler.notification_channels.webhook import WebhookError
from handler.redis_handler import low_prio_queue
from models.notification import NotificationKind, NotificationLevel, NotificationTopic
from models.notification_channel import NotificationChannelType
from models.user import Role

from .fixtures import make_notification


def _channel(**overrides: Any) -> MagicMock:
    fields = {
        "id": 3,
        "user_id": 5,
        "name": "Discord",
        "enabled": True,
        "min_level": NotificationLevel.INFO,
        "topics": None,
    }
    return MagicMock(**{**fields, **overrides})


class TestForwards:
    @pytest.mark.parametrize(
        "min_level,level,expected",
        [
            (NotificationLevel.INFO, NotificationLevel.SUCCESS, True),
            (NotificationLevel.WARNING, NotificationLevel.SUCCESS, False),
            (NotificationLevel.WARNING, NotificationLevel.ERROR, True),
            (NotificationLevel.ERROR, NotificationLevel.WARNING, False),
        ],
    )
    def test_by_level(
        self,
        min_level: NotificationLevel,
        level: NotificationLevel,
        expected: bool,
    ) -> None:
        assert (
            forwards(_channel(min_level=min_level), make_notification(level=level))
            is expected
        )

    @pytest.mark.parametrize(
        "kind,expected",
        [
            (NotificationKind.SCAN_FAILED, True),
            (NotificationKind.TASK_FAILED, False),
            ("argosy.sync_done", True),
        ],
    )
    def test_by_topic(self, kind: str, expected: bool) -> None:
        channel = _channel(topics=[NotificationTopic.SCANS, NotificationTopic.CUSTOM])

        assert forwards(channel, make_notification(kind=kind)) is expected


class TestEnqueue:
    def test_queues_each_channel_that_wants_it(self, mocker: MockerFixture) -> None:
        mocker.patch.object(
            db_notification_channel_handler,
            "get_deliverable_channels",
            return_value=[
                _channel(id=1, user_id=5),
                _channel(id=2, user_id=5, min_level=NotificationLevel.ERROR),
                _channel(id=3, user_id=6),
            ],
        )
        enqueue = mocker.patch.object(low_prio_queue, "enqueue")

        enqueue_channel_deliveries([(5, make_notification())])

        [call] = enqueue.call_args_list
        assert call.args == (deliver_to_channel,)
        assert call.kwargs["kwargs"]["channel_id"] == 1
        assert call.kwargs["kwargs"]["notification"]["id"] == 7
        assert call.kwargs["result_ttl"] == 0

    def test_never_raises_into_the_inbox(self, mocker: MockerFixture) -> None:
        mocker.patch.object(
            db_notification_channel_handler,
            "get_deliverable_channels",
            side_effect=RuntimeError("database gone"),
        )

        enqueue_channel_deliveries([(5, make_notification())])


class TestSendToChannel:
    async def test_an_apprise_channel_goes_out_through_apprise(
        self, mocker: MockerFixture
    ) -> None:
        send = mocker.patch.object(apprise_channel, "send")
        channel = _channel(
            type=NotificationChannelType.APPRISE,
            config=seal_config({"service": "ntfy", "fields": {"targets": ["romm"]}}),
        )
        message = sample_message()

        await send_to_channel(channel, message, allow_private=True)

        send.assert_called_once_with("ntfy", {"targets": ["romm"]}, message)

    async def test_only_an_admins_apprise_channel_goes_out(
        self, mocker: MockerFixture
    ) -> None:
        send = mocker.patch.object(apprise_channel, "send")
        channel = _channel(
            type=NotificationChannelType.APPRISE,
            config=seal_config({"service": "ntfy", "fields": {"targets": ["romm"]}}),
        )

        with pytest.raises(AppriseError, match="Only admins"):
            await send_to_channel(channel, sample_message(), allow_private=False)

        send.assert_not_called()

    async def test_a_webhook_gets_its_url_and_secret(
        self, mocker: MockerFixture
    ) -> None:
        send = mocker.patch.object(webhook, "send", AsyncMock())
        channel = _channel(
            type=NotificationChannelType.WEBHOOK,
            config=seal_config({"url": "https://hooks.example.com", "secret": "k"}),
        )

        await send_to_channel(channel, sample_message(), allow_private=False)

        assert send.await_args is not None
        config, _ = send.await_args.args
        assert config == {"url": "https://hooks.example.com", "secret": "k"}


class TestDeliverToChannel:
    @pytest.fixture
    def db(self, mocker: MockerFixture) -> MockType:
        handler = mocker.patch.object(delivery, "db_notification_channel_handler")
        handler.get_channel_for_delivery.return_value = (_channel(), Role.USER)
        handler.turn_off_if_failing.return_value = False
        return handler

    @pytest.fixture
    def send(self, mocker: MockerFixture) -> MockType:
        return mocker.patch.object(delivery, "send_to_channel")

    def _run(self) -> None:
        deliver_to_channel(3, make_notification().model_dump(mode="json"))

    def test_records_a_delivery(self, db: MockType, send: MockType) -> None:
        self._run()

        assert send.await_args is not None
        assert send.await_args.kwargs == {"allow_private": False}
        db.record_delivery.assert_called_once_with(3)

    def test_an_admins_channel_may_reach_the_local_network(
        self, db: MockType, send: MockType
    ) -> None:
        db.get_channel_for_delivery.return_value = (_channel(), Role.ADMIN)

        self._run()

        assert send.await_args is not None
        assert send.await_args.kwargs == {"allow_private": True}

    def test_skips_a_channel_turned_off_meanwhile(
        self, db: MockType, send: MockType
    ) -> None:
        db.get_channel_for_delivery.return_value = (_channel(enabled=False), Role.ADMIN)

        self._run()

        send.assert_not_called()

    def test_skips_an_address_changed_since_it_was_queued(
        self, db: MockType, send: MockType
    ) -> None:
        db.get_channel_for_delivery.return_value = (
            _channel(confirmed_at=None),
            Role.USER,
        )

        self._run()

        send.assert_not_called()

    def test_a_failure_with_retries_left_is_raised_for_rq(
        self, mocker: MockerFixture, db: MockType, send: MockType
    ) -> None:
        send.side_effect = WebhookError("discord.com answered 502")
        mocker.patch.object(
            delivery, "get_current_job", return_value=MagicMock(retries_left=2)
        )

        with pytest.raises(WebhookError):
            self._run()

        db.record_failure.assert_called_once_with(
            3, "discord.com answered 502", counts=False
        )

    def test_the_last_failure_counts_and_can_turn_the_channel_off(
        self, mocker: MockerFixture, db: MockType, send: MockType
    ) -> None:
        send.side_effect = WebhookError("discord.com answered 404")
        mocker.patch.object(
            delivery, "get_current_job", return_value=MagicMock(retries_left=0)
        )
        db.turn_off_if_failing.return_value = True
        tell = mocker.patch.object(delivery, "_tell_owner_channel_is_off")

        self._run()

        db.record_failure.assert_called_once_with(
            3, "discord.com answered 404", counts=True
        )
        assert tell.await_args is not None
        channel, error = tell.await_args.args
        assert (channel.id, error) == (3, "discord.com answered 404")
