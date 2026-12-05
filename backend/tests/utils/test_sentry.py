import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from sentry_sdk.types import Breadcrumb, Event

from utils import get_version
from utils.sentry import _redact_breadcrumb, _redact_event, init_sentry


def test_init_sentry_skips_the_sdk_without_a_dsn():
    with (
        patch("utils.sentry.SENTRY_DSN", None),
        patch("sentry_sdk.init") as mock_init,
    ):
        init_sentry()

    mock_init.assert_not_called()


def test_init_sentry_starts_the_sdk_with_a_dsn():
    dsn = "https://key@sentry.example.com/1"
    with (
        patch("utils.sentry.SENTRY_DSN", dsn),
        patch("sentry_sdk.init") as mock_init,
    ):
        init_sentry()

    mock_init.assert_called_once_with(
        dsn=dsn,
        release=f"romm@{get_version()}",
        before_send=_redact_event,
        before_breadcrumb=_redact_breadcrumb,
    )


def test_an_event_reaches_sentry_without_provider_credentials():
    url = "https://api.mobygames.com/v1/games?limit=1&api_key=SECRET"
    event: Event = {
        "logentry": {"message": f"Client error '401' for url '{url}'"},
        "exception": {
            "values": [
                {
                    "value": f"Client error for url '{url}'",
                    "stacktrace": {"frames": [{"vars": {"request": f"<GET {url}>"}}]},
                }
            ]
        },
        "level": "error",
    }

    redacted = _redact_event(event, {})

    assert "SECRET" not in str(redacted)
    assert redacted["level"] == "error"
    assert redacted["logentry"] == {
        "message": "Client error '401' for url "
        "'https://api.mobygames.com/v1/games?limit=1&api_key=***'"
    }


def test_a_breadcrumb_reaches_sentry_without_provider_credentials():
    crumb: Breadcrumb = {
        "message": "HTTP Request: GET https://x.test/?y=SECRET",
        "level": "info",
    }

    assert _redact_breadcrumb(crumb, {}) == {
        "message": "HTTP Request: GET https://x.test/?y=***",
        "level": "info",
    }


def test_init_sentry_never_loads_the_sdk_without_a_dsn():
    backend_root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(backend_root)}
    env.pop("SENTRY_DSN", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from utils.sentry import init_sentry\n"
            "init_sentry()\n"
            "print('LOADED:' + str('sentry_sdk' in sys.modules))\n",
        ],
        cwd=backend_root,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.rpartition("LOADED:")[2].strip() == "False"


RA_PASSWORD = "hunter2-pw-secret"  # nosec B105
RA_TOKEN = "connect-tok-123"  # nosec B105


def test_an_event_reaches_sentry_without_an_ra_password_or_token():
    event: Event = {
        "logentry": {"message": f"login failed for u=alice&p={RA_PASSWORD}"},
        "exception": {
            "values": [
                {
                    "value": f"POST failed, body r=login2&u=alice&p={RA_PASSWORD}",
                    "stacktrace": {
                        "frames": [
                            {
                                "vars": {
                                    "password": RA_PASSWORD,
                                    "body": {
                                        "retroachievements": {
                                            "username": "alice",
                                            "token": RA_TOKEN,
                                        }
                                    },
                                    "ra_login_sealed": "gAAAA-sealed",
                                }
                            }
                        ]
                    },
                }
            ]
        },
        "breadcrumbs": {
            "values": [{"data": {"Token": RA_TOKEN, "url": "https://x.test/"}}]
        },
        "extra": {"retroachievements": {"username": "alice", "token": RA_TOKEN}},
        "request": {
            "url": "https://romm.test/api/users/1/ra/login",
            "data": json.dumps({"username": "alice", "password": RA_PASSWORD}),
        },
        "level": "error",
    }

    redacted = _redact_event(event, {})

    assert RA_PASSWORD not in str(redacted)
    assert RA_TOKEN not in str(redacted)
    assert "gAAAA-sealed" not in str(redacted)
    assert redacted["extra"] == {"retroachievements": "***"}
    assert redacted["request"]["data"] == {"username": "alice", "password": "***"}
    assert "https://x.test/" in str(redacted["breadcrumbs"])
    assert redacted["level"] == "error"


def test_a_form_request_body_reaches_sentry_without_the_password():
    event: Event = {"request": {"data": f"r=login2&u=alice&p={RA_PASSWORD}"}}

    redacted = _redact_event(event, {})

    assert redacted["request"]["data"] == "r=login2&u=alice&p=***"


def test_a_breadcrumb_reaches_sentry_without_a_token_in_its_data():
    crumb: Breadcrumb = {
        "message": "activate",
        "data": {"retroachievements": {"username": "alice", "token": RA_TOKEN}},
    }

    redacted = _redact_breadcrumb(crumb, {})

    assert RA_TOKEN not in str(redacted)
    assert redacted["data"] == {"retroachievements": "***"}


def test_ordinary_keys_are_left_alone():
    event: Event = {"extra": {"step": "p=1", "group": 3, "players": ["p1"]}}

    assert _redact_event(event, {}) == {
        "extra": {"step": "p=***", "group": 3, "players": ["p1"]}
    }
