import logging
import os
import re
from collections.abc import Mapping
from pprint import pformat
from types import MappingProxyType
from typing import Any, Final

from colorama import Fore, Style, init

from config import FORCE_COLOR, LOGLEVEL, NO_COLOR

RED = Fore.RED
LIGHTRED = Fore.LIGHTRED_EX
GREEN = Fore.GREEN
LIGHTYELLOW = Fore.LIGHTYELLOW_EX
YELLOW = Fore.YELLOW
BLUE = Fore.BLUE
CYAN = Fore.CYAN
LIGHTMAGENTA = Fore.LIGHTMAGENTA_EX
RESET = Fore.RESET
RESET_ALL = Style.RESET_ALL

LOGGING_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "romm": {
            "()": "logger.formatter.Formatter",
        }
    },
    "handlers": {
        "default": {
            "formatter": "romm",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
        }
    },
    "root": {
        "handlers": ["default"],
        "level": LOGLEVEL,
    },
    "loggers": {
        "uvicorn": {
            "level": LOGLEVEL,
            "handlers": ["default"],
            "propagate": False,
        },
        "uvicorn.error": {
            "level": LOGLEVEL,
            "handlers": ["default"],
            "propagate": False,
        },
        "uvicorn.access": {
            # Suppress HTTP access logs unless the user has explicitly opted into DEBUG logging.
            "level": "DEBUG" if LOGLEVEL == "DEBUG" else "WARNING",
            "handlers": ["default"],
            "propagate": False,
        },
    },
}


# Strips ANSI SGR escapes (colors) embedded by `highlight()`; they render as
# colors on a terminal but as garbage anywhere else (e.g. a browser log view).
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    """Remove ANSI SGR (color) escape sequences from a string."""
    return _ANSI_RE.sub("", text)


# Characters that move a terminal's cursor, start a line in some viewer, reorder
# text, or can't be encoded. Tab and newline are matched apart.
_CONTROL_CHARS: Final = (
    r"\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff"
)
_COLORS: Final = "|".join(
    re.escape(code)
    for code in (
        RED,
        LIGHTRED,
        GREEN,
        LIGHTYELLOW,
        YELLOW,
        BLUE,
        CYAN,
        LIGHTMAGENTA,
        RESET,
        RESET_ALL,
    )
)
_CONTROL_RE: Final = re.compile(rf"({_COLORS})|[{_CONTROL_CHARS}]")
_CONTROL_OR_NEWLINE_RE: Final = re.compile(rf"({_COLORS})|[\n{_CONTROL_CHARS}]")
_BLOCK_INDENT: Final = "    "


def _escape_match(match: re.Match[str]) -> str:
    # The colours are the ones `highlight()` adds.
    return match[1] or match[0].encode("unicode_escape").decode()


def escape_control(text: str, *, keep_newlines: bool = False) -> str:
    """Show control characters as escapes, so logged text can't pass for log structure."""
    pattern = _CONTROL_RE if keep_newlines else _CONTROL_OR_NEWLINE_RE
    return pattern.sub(_escape_match, text)


def _indent_block(text: str) -> str:
    """A traceback with every line indented, so none can pass for a separate log line."""
    return "\n".join(
        _BLOCK_INDENT + line
        for line in escape_control(text, keep_newlines=True).split("\n")
    )


SENSITIVE_KEYS: Final = {
    "Authorization",
    "Client-ID",
    "Client-Secret",
    "client_id",
    "client_secret",
    "api_key",
    "ssid",
    "sspassword",
    "devid",
    "devpassword",
    "token",
    "y",
    "password",
    "p",
    "retroachievements",
    "ra_login_sealed",
}
# Only one-letter keys are anchored, so `p=` masks but `step=` doesn't, while a
# longer key still masks as a suffix (`authtoken=`, `access_token=`).
_SHORT_KEYS: Final = "|".join(re.escape(k) for k in SENSITIVE_KEYS if len(k) == 1)
_LONG_KEYS: Final = "|".join(re.escape(k) for k in SENSITIVE_KEYS if len(k) > 1)
SENSITIVE_KEYS_REGEX: Final = re.compile(
    rf"({_LONG_KEYS}|(?<![A-Za-z0-9])(?:{_SHORT_KEYS}))=[^&\s\"']*",
    re.IGNORECASE,
)
# The same secrets as JSON members, as a request body or a bytes repr shows them.
# No closing quote is required, so a value cut short by truncation still masks.
SENSITIVE_JSON_KEYS_REGEX: Final = re.compile(
    rf"\"({'|'.join(re.escape(k) for k in SENSITIVE_KEYS)})\"\s*:\s*\"[^\"]*",
    re.IGNORECASE,
)


STDOUT_ONLY_ATTR: Final = "stdout_only"
# Pass as `extra=` on a record that carries a usable secret: stdout shows it in
# full, while the log stream and Sentry only ever see the redacted record.
STDOUT_ONLY: Final[Mapping[str, object]] = MappingProxyType({STDOUT_ONLY_ATTR: True})
# The leading underscore keeps Sentry from copying it into an event's extras.
_UNREDACTED_ATTR: Final = "_unredacted_message"


def redact_sensitive(text: str) -> str:
    """Mask sensitive values (api keys, tokens, …) in a log string."""
    text = SENSITIVE_KEYS_REGEX.sub(r"\1=***", text)
    return SENSITIVE_JSON_KEYS_REGEX.sub(r'"\1": "***', text)


class RedactFilter(logging.Filter):
    """Mask sensitive values in the record itself, before any handler or hook reads it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # A filter that raises reaches the caller, so leave the error for handleError to report.
            return True
        redacted = redact_sensitive(message)
        if redacted == message:
            return True
        if getattr(record, STDOUT_ONLY_ATTR, False):
            setattr(record, _UNREDACTED_ATTR, message)
        # Keep the template so Sentry still groups the event by it.
        msg = record.msg if hasattr(record, "pprint") else _redact_part(record.msg)
        args = _redact_args(record.args)
        try:
            kept = (str(msg) % args if args else str(msg)) == redacted
        except TypeError, ValueError, KeyError:
            kept = False
        if kept:
            record.msg, record.args = msg, args
        elif not hasattr(record, "pprint"):
            # The secret spans the template and an argument, so only the flat text is safe.
            record.msg, record.args = redacted, None
        return True


def _redact_part(value: object) -> object:
    text = str(value)
    redacted = redact_sensitive(text)
    return value if redacted == text else redacted


def _redact_args(args: Any) -> Any:
    if isinstance(args, Mapping):
        return {key: _redact_part(value) for key, value in args.items()}
    if isinstance(args, tuple):
        return tuple(_redact_part(value) for value in args)
    return args


# Generic names an island gives its routes, socket handlers and tasks.
ISLAND_ENTRY_MODULES = frozenset({"endpoints", "sockets", "tasks"})


def resolve_module_name(record: logging.LogRecord) -> str:
    """Derive the semantic module name shown in logs."""
    explicit = getattr(record, "module_name", None)
    if explicit is not None:
        return str(explicit)

    module = record.module
    if not record.pathname:
        return module
    folder = os.path.dirname(record.pathname)
    parent = os.path.basename(folder)
    grandparent_folder = os.path.dirname(folder)
    if (
        module in ISLAND_ENTRY_MODULES
        and os.path.basename(grandparent_folder) == "islands"
    ):
        return parent
    # An island's routes may be split into an `endpoints/` package.
    if (
        parent in ISLAND_ENTRY_MODULES
        and os.path.basename(os.path.dirname(grandparent_folder)) == "islands"
    ):
        return os.path.basename(grandparent_folder)
    if module == "__init__" and parent:
        return parent
    return module


def should_strip_ansi() -> bool:
    """Determine if ANSI escape codes should be stripped."""
    # Check if an explicit environment variable is set to control color behavior
    if FORCE_COLOR:
        return False
    if NO_COLOR:
        return True
    # Default: do not strip (Docker will handle colors)
    return False


# Initialize Colorama once, considering different environments
init(strip=should_strip_ansi())


class Formatter(logging.Formatter):
    """
    Logger formatter.
    """

    def format(self, record: logging.LogRecord) -> str:
        """
        Formats a log record with color-coded output based on the log level.

        Args:
            record: The log record to format.

        Returns:
            The formatted log record as a string.
        """
        unredacted = getattr(record, _UNREDACTED_ATTR, None)
        exc_text = (
            self.formatException(record.exc_info)
            if record.exc_info
            else record.exc_text
        )
        stack_info = record.stack_info
        if unredacted is not None:
            # Only the message is shown in full: a traceback can carry other secrets.
            exc_text = redact_sensitive(exc_text) if exc_text else None
            stack_info = redact_sensitive(stack_info) if stack_info else None

        if hasattr(record, "pprint"):
            # RedactFilter leaves a pprint record's msg untouched, so it prints as
            # is. pformat escapes the strings inside, and its newlines are layout.
            message = pformat(record.msg)
        else:
            message = escape_control(
                (record.getMessage() if unredacted is None else unredacted).rstrip()
            )
        # Format a copy so later handlers and the Sentry hook still see the redacted record.
        record = logging.makeLogRecord(
            {
                **vars(record),
                "msg": message,
                "args": None,
                "exc_info": None,
                "exc_text": _indent_block(exc_text) if exc_text else None,
                "stack_info": _indent_block(stack_info) if stack_info else None,
            }
        )
        level = "%(levelname)s"
        dots = f"{RESET}:"
        module_label = resolve_module_name(record).lower()
        identifier = f"\t  {BLUE}[RomM]{LIGHTMAGENTA}[{module_label}]"
        identifier_warning = f"  {BLUE}[RomM]{LIGHTMAGENTA}[{module_label}]"
        identifier_critical = f" {BLUE}[RomM]{LIGHTMAGENTA}[{module_label}]"
        msg = f"{RESET_ALL}%(message)s"
        date = f"{CYAN}[%(asctime)s] "
        formats = {
            logging.DEBUG: f"{LIGHTMAGENTA}{level}{dots}{identifier}{date}{msg}",
            logging.INFO: f"{GREEN}{level}{dots}{identifier}{date}{msg}",
            logging.WARNING: f"{YELLOW}{level}{dots}{identifier_warning}{date}{msg}",
            logging.ERROR: f"{LIGHTRED}{level}{dots}{identifier}{date}{msg}",
            logging.CRITICAL: f"{RED}{level}{dots}{identifier_critical}{date}{msg}",
        }
        log_fmt = formats.get(record.levelno)
        formatter = logging.Formatter(fmt=log_fmt, datefmt="%Y-%m-%d %H:%M:%S")
        output = formatter.format(record)
        return output if unredacted is not None else redact_sensitive(output)


def highlight(msg: str = "", color: str = YELLOW) -> str:
    """
    Highlights the message to send to the fancylog.

    Args:
        msg: Message to log.
        color: Highlight with specific color. Available colors: RED, GREEN, YELLOW, BLUE.

    Returns:
        The highlighted message as a string.
    """
    return f"{color}{msg}{RESET_ALL}"
