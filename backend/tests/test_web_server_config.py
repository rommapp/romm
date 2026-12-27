"""Guards the serving-layer settings that live outside Python."""

import importlib
import re
from pathlib import Path

import pytest

from config import MAX_SOCKET_MESSAGE_BYTES

REPO_ROOT = Path(__file__).resolve().parents[2]
NGINX_CONF = REPO_ROOT / "docker" / "nginx" / "default.conf"
DOCKERFILE = REPO_ROOT / "docker" / "Dockerfile"
GUNICORN_RUN = REPO_ROOT / "docker" / "s6-overlay" / "s6-rc.d" / "romm-gunicorn" / "run"
ENV_TEMPLATE = REPO_ROOT / "env.template"

# nginx's own default upstream keepalive_timeout, which gunicorn must outlive.
NGINX_UPSTREAM_IDLE_TIMEOUT = 60

# nginx enables upstream keepalive by default from this release. Below it the
# pool is off entirely and the timeout invariant stops meaning anything.
NGINX_UPSTREAM_KEEPALIVE_SINCE = (1, 29, 7)

# njs 0.9.7 dropped the "js vm init njs" notice it logged on every start. nginx
# 1.30.0 also shipped builds bundling njs 0.9.6, so 1.30.1 is the first release
# that never logs it.
NJS_QUIET_STARTUP_SINCE = (1, 30, 1)

REQUIRED_GZIP_TYPES = [
    "application/wasm",  # EmulatorJS, js-dos and FAKE-08 cores
    "image/svg+xml",  # player logos and favicons
    "application/json",
    "application/javascript",
    "text/css",
]


def _gunicorn_keepalive() -> int:
    match = re.search(
        r'--keep-alive "\$\{WEB_SERVER_KEEPALIVE:-(\d+)\}"', GUNICORN_RUN.read_text()
    )
    assert match, "could not read the gunicorn --keep-alive default"
    return int(match.group(1))


@pytest.fixture(scope="module")
def gzip_types() -> set[str]:
    match = re.search(r"\bgzip_types\s+([^;]+);", NGINX_CONF.read_text())
    assert match, "no gzip_types directive in the nginx config"
    return set(match.group(1).split())


@pytest.mark.parametrize("media_type", REQUIRED_GZIP_TYPES)
def test_compressible_types_are_gzipped(gzip_types: set[str], media_type: str) -> None:
    assert media_type in gzip_types, f"{media_type} would be served uncompressed"


def _format(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


def _nginx_version() -> tuple[int, ...]:
    match = re.search(r"^ARG NGINX_VERSION=(\S+)", DOCKERFILE.read_text(), re.M)
    assert match, "docker/Dockerfile is missing an ARG NGINX_VERSION pin"
    return tuple(int(part) for part in match.group(1).split("."))


def test_nginx_defaults_upstream_keepalive_on() -> None:
    version = _nginx_version()
    assert version >= NGINX_UPSTREAM_KEEPALIVE_SINCE, (
        f"nginx {_format(version)} does not pool upstream connections by default, "
        f"so every API request opens a new one"
    )


def test_nginx_starts_without_the_njs_notice() -> None:
    version = _nginx_version()
    assert version >= NJS_QUIET_STARTUP_SINCE, (
        f"nginx {_format(version)} bundles an njs that logs a 'js vm init njs' "
        f"notice on every start, because the config imports a VM at the http level"
    )


def test_gunicorn_outlives_nginx_upstream_idle_timeout() -> None:
    assert _gunicorn_keepalive() > NGINX_UPSTREAM_IDLE_TIMEOUT


def test_env_template_documents_the_same_keepalive_default() -> None:
    match = re.search(r"^WEB_SERVER_KEEPALIVE=(\d+)", ENV_TEMPLATE.read_text(), re.M)
    assert match, "env.template is missing WEB_SERVER_KEEPALIVE"
    assert int(match.group(1)) == _gunicorn_keepalive()


def test_gunicorn_bounds_the_websocket_messages_it_buffers() -> None:
    match = re.search(r"--worker-class (\S+)", GUNICORN_RUN.read_text())
    assert match, "could not read the gunicorn --worker-class"
    module, name = match.group(1).rsplit(".", 1)
    worker = getattr(importlib.import_module(module), name)

    assert worker.CONFIG_KWARGS["ws_max_size"] == MAX_SOCKET_MESSAGE_BYTES


def test_image_ships_compiled_bytecode() -> None:
    """Runtime caching is off, so uncompiled modules recompile on every start."""
    dockerfile = DOCKERFILE.read_text()
    assert re.search(r"^ENV PYTHONDONTWRITEBYTECODE=1", dockerfile, re.M)
    assert re.search(r"^ENV UV_COMPILE_BYTECODE=1", dockerfile, re.M)
    assert re.search(r"^RUN python3 -m compileall -q /backend$", dockerfile, re.M)


def _gunicorn_trusted_proxies() -> str:
    match = re.search(
        r'--forwarded-allow-ips="\$\{FORWARDED_ALLOW_IPS:-([^}]+)\}"',
        GUNICORN_RUN.read_text(),
    )
    assert match, "could not read the gunicorn --forwarded-allow-ips default"
    return match.group(1)


def test_client_addresses_are_trusted_only_from_private_proxies() -> None:
    """A client can't choose its own address by sending X-Forwarded-For."""
    trusted = _gunicorn_trusted_proxies().split(",")

    assert "*" not in trusted
    assert "127.0.0.1" in trusted


def test_env_template_documents_the_same_trusted_proxies() -> None:
    assert (
        f"FORWARDED_ALLOW_IPS={_gunicorn_trusted_proxies()} "
        in ENV_TEMPLATE.read_text()
    )
