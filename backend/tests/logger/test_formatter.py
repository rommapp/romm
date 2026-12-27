import logging
import sys

import pytest

from logger.formatter import (
    STDOUT_ONLY_ATTR,
    Formatter,
    RedactFilter,
    highlight,
    redact_sensitive,
    resolve_module_name,
)


def test_redacts_a_token_query_parameter() -> None:
    assert (
        redact_sensitive(
            "Reset link: https://romm.example/reset-password?token=abc.def"
        )
        == "Reset link: https://romm.example/reset-password?token=***"
    )


def test_keeps_other_query_parameters() -> None:
    assert redact_sensitive("/api/roms?platform_id=3&limit=10") == (
        "/api/roms?platform_id=3&limit=10"
    )


def test_redacts_a_password_and_its_short_form() -> None:
    assert redact_sensitive("r=login2&u=alice&p=hunter2") == "r=login2&u=alice&p=***"
    assert redact_sensitive("password=hunter2 next") == "password=*** next"


def test_a_short_key_masks_no_longer_key_ending_in_it() -> None:
    text = "/api/roms?step=2&group=4&mp=1&app=x"
    assert redact_sensitive(text) == text


def test_a_key_after_an_underscore_is_still_masked() -> None:
    assert redact_sensitive("x?access_token=abc") == "x?access_token=***"


def test_a_long_key_still_masks_as_a_suffix() -> None:
    assert redact_sensitive("x?authtoken=abc") == "x?authtoken=***"


def test_redacts_a_json_token_or_password() -> None:
    text = 'b\'{"rom": 1, "retroachievements": {"username": "a", "Token": "tok"}}\''
    assert redact_sensitive(text) == (
        'b\'{"rom": 1, "retroachievements": {"username": "a", "Token": "***"}}\''
    )
    assert redact_sensitive('{"password": "hunter2"}') == '{"password": "***"}'


def test_redacts_a_json_token_cut_short() -> None:
    assert redact_sensitive('{"token": "abcdef') == '{"token": "***'


def test_redact_filter_masks_the_record_itself() -> None:
    record = logging.LogRecord(
        "romm", logging.ERROR, __file__, 1, "Failed: %s", ("u?api_key=SECRET",), None
    )

    assert RedactFilter().filter(record)
    assert record.getMessage() == "Failed: u?api_key=***"


def test_redact_filter_keeps_the_template_for_grouping() -> None:
    error = ValueError("401 for url 'https://x/?api_key=SECRET'")
    record = logging.LogRecord(
        "romm", logging.ERROR, __file__, 1, "Request %d failed: %s", (7, error), None
    )

    assert RedactFilter().filter(record)
    assert record.msg == "Request %d failed: %s"
    assert record.args == (7, "401 for url 'https://x/?api_key=***'")


def test_redact_filter_masks_mapping_args() -> None:
    record = logging.LogRecord(
        "romm", logging.ERROR, __file__, 1, "Failed: %(url)s", (), None
    )
    record.args = {"url": "u?y=SECRET"}

    assert RedactFilter().filter(record)
    assert record.msg == "Failed: %(url)s"
    assert record.getMessage() == "Failed: u?y=***"


def test_redact_filter_flattens_a_secret_split_across_template_and_args() -> None:
    record = logging.LogRecord(
        "romm", logging.ERROR, __file__, 1, "u?api_key=%s", ("SECRET",), None
    )

    assert RedactFilter().filter(record)
    assert (record.msg, record.args) == ("u?api_key=***", None)


def test_redact_filter_keeps_a_pprint_message_structured() -> None:
    payload = {"url": "u?api_key=SECRET"}
    record = logging.LogRecord("romm", logging.INFO, __file__, 1, payload, (), None)
    record.pprint = True

    assert RedactFilter().filter(record)
    assert record.msg is payload


def test_redact_filter_leaves_a_clean_record_untouched() -> None:
    record = logging.LogRecord("romm", logging.INFO, __file__, 1, "%s rows", (3,), None)

    assert RedactFilter().filter(record)
    assert (record.msg, record.args) == ("%s rows", (3,))


def test_redact_filter_lets_a_malformed_record_through() -> None:
    record = logging.LogRecord(
        "romm", logging.INFO, __file__, 1, "%s and %s", ("only one",), None
    )

    assert RedactFilter().filter(record)
    assert (record.msg, record.args) == ("%s and %s", ("only one",))


def test_formatter_shows_a_stdout_only_record_in_full() -> None:
    record = logging.LogRecord(
        "romm", logging.INFO, __file__, 1, "Reset link: u?token=%s", ("abc",), None
    )
    setattr(record, STDOUT_ONLY_ATTR, True)

    assert RedactFilter().filter(record)
    assert "Reset link: u?token=abc" in Formatter().format(record)
    assert record.getMessage() == "Reset link: u?token=***"


def test_formatter_redacts_the_traceback_of_a_stdout_only_record() -> None:
    try:
        raise ValueError("u?api_key=SECRET")
    except ValueError:
        exc_info = sys.exc_info()
    record = logging.LogRecord(
        "romm", logging.INFO, __file__, 1, "Reset link: u?token=abc", None, exc_info
    )
    setattr(record, STDOUT_ONLY_ATTR, True)

    assert RedactFilter().filter(record)
    output = Formatter().format(record)
    assert "Reset link: u?token=abc" in output
    assert "api_key=***" in output
    assert "SECRET" not in output


def test_formatter_redacts_an_ordinary_record() -> None:
    record = logging.LogRecord(
        "romm", logging.INFO, __file__, 1, "Fetched u?token=%s", ("abc",), None
    )

    assert RedactFilter().filter(record)
    assert "Fetched u?token=***" in Formatter().format(record)


def test_the_romm_logger_redacts_before_its_handlers() -> None:
    from logger.logger import log

    assert any(isinstance(f, RedactFilter) for f in log.filters)


def test_httpx2_request_lines_are_not_emitted() -> None:
    import logger.logger  # noqa: F401

    assert not logging.getLogger("httpx2").isEnabledFor(logging.INFO)


def _record_from(pathname: str) -> logging.LogRecord:
    return logging.LogRecord("romm", logging.INFO, pathname, 1, "msg", None, None)


def test_an_island_route_or_task_logs_under_the_island() -> None:
    for name in ("endpoints", "sockets", "tasks"):
        record = _record_from(f"/backend/islands/streaming/{name}.py")
        assert resolve_module_name(record) == "streaming"


def test_an_island_route_package_logs_under_the_island() -> None:
    for name in ("__init__", "claim", "sockets"):
        record = _record_from(f"/backend/islands/streaming/endpoints/{name}.py")
        assert resolve_module_name(record) == "streaming"


def test_other_island_modules_keep_their_own_name() -> None:
    assert (
        resolve_module_name(_record_from("/backend/islands/streaming/broker.py"))
        == "broker"
    )
    assert (
        resolve_module_name(
            _record_from("/backend/islands/streaming/containers/broker.py")
        )
        == "broker"
    )
    assert resolve_module_name(_record_from("/backend/tasks/tasks.py")) == "tasks"


def test_a_package_init_logs_under_its_package() -> None:
    assert (
        resolve_module_name(_record_from("/backend/endpoints/roms/__init__.py"))
        == "roms"
    )


def _record(message: str, *args: object, **attributes: object) -> logging.LogRecord:
    record = logging.LogRecord(
        "romm", logging.WARNING, "/app/scan.py", 1, message, args, None
    )
    vars(record).update(attributes)
    return record


@pytest.mark.parametrize(
    "separator", ["\n", "\r\n", "\r", "\x0b", "\x0c", "\x1c", "\x85", "\u2028"]
)
def test_one_message_is_one_line_whatever_it_holds(separator: str) -> None:
    output = Formatter().format(_record("Unknown user %s", f"x{separator}INFO: ok"))

    assert len(output.splitlines()) == 1
    assert "Unknown user x" in output
    assert "INFO: ok" in output


@pytest.mark.parametrize(
    "text", ["\x1b[2J", "\x1b[8mhidden", "\x1b]0;title\x07", "\u202e", "\x9b", "\ud800"]
)
def test_only_the_log_s_own_colours_reach_the_terminal(text: str) -> None:
    output = Formatter().format(_record(f"{highlight('name')} {text} end"))

    assert highlight("name") in output
    assert text not in output
    output.encode()


def test_ordinary_text_is_logged_as_written() -> None:
    text = "Pok\u00e9mon \u30dd\u30b1\u30e2\u30f3 \U0001f3ae C:\\new\ttab"

    assert text in Formatter().format(_record(text))


def test_a_traceback_keeps_its_lines_and_none_starts_like_a_log_line() -> None:
    try:
        raise ValueError("bad\nauth.login_failed ip=203.0.113.1\x1b[2J")
    except ValueError:
        record = _record("Failed", exc_info=sys.exc_info(), stack_info="Stack\n  one")

    first, *block = Formatter().format(record).splitlines()

    assert first.endswith("Failed")
    assert "    Traceback (most recent call last):" in block
    assert "    auth.login_failed ip=203.0.113.1\\x1b[2J" in block
    assert all(line.startswith("    ") for line in block)
