import gc
import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import main
import pytest
from pytest_mock import MockerFixture

from handler.database import base_handler

GUNICORN_CONF = Path(__file__).parents[2] / "docker" / "gunicorn" / "gunicorn.conf.py"


@pytest.fixture
def gc_disable(mocker: MockerFixture) -> MagicMock:
    # Loading the config turns the GC off, which must not leak into the test run.
    disable = MagicMock()
    mocker.patch.object(gc, "disable", disable)
    return disable


@pytest.fixture
def load_conf(
    gc_disable: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str | None], ModuleType]:
    def load(preload: str | None) -> ModuleType:
        if preload is None:
            monkeypatch.delenv("WEB_SERVER_PRELOAD", raising=False)
        else:
            monkeypatch.setenv("WEB_SERVER_PRELOAD", preload)
        spec = importlib.util.spec_from_file_location("gunicorn_conf", GUNICORN_CONF)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return load


@pytest.mark.parametrize("preload", [None, "true"])
def test_preload_is_on_by_default_and_pauses_the_gc(
    load_conf: Callable[[str | None], ModuleType],
    gc_disable: MagicMock,
    preload: str | None,
) -> None:
    conf = load_conf(preload)

    assert conf.preload_app is True
    gc_disable.assert_called_once_with()


def test_when_ready_builds_the_schema_before_freezing(
    load_conf: Callable[[str | None], ModuleType], mocker: MockerFixture
) -> None:
    conf = load_conf(None)
    calls = MagicMock()
    mocker.patch.object(main.app, "openapi", calls.openapi)
    mocker.patch.object(gc, "freeze", calls.freeze)
    mocker.patch.object(gc, "enable", calls.enable)

    conf.when_ready(MagicMock())

    assert [name for name, *_ in calls.mock_calls] == ["openapi", "freeze", "enable"]


def test_post_fork_drops_inherited_pool_connections_without_closing(
    load_conf: Callable[[str | None], ModuleType], mocker: MockerFixture
) -> None:
    conf = load_conf(None)
    dispose = mocker.patch.object(base_handler.sync_engine, "dispose")

    conf.post_fork(MagicMock(), MagicMock())

    dispose.assert_called_once_with(close=False)


def test_without_preload_every_hook_is_a_no_op(
    load_conf: Callable[[str | None], ModuleType],
    gc_disable: MagicMock,
    mocker: MockerFixture,
) -> None:
    conf = load_conf("false")
    openapi = mocker.patch.object(main.app, "openapi")
    freeze = mocker.patch.object(gc, "freeze")
    dispose = mocker.patch.object(base_handler.sync_engine, "dispose")

    conf.when_ready(MagicMock())
    conf.post_fork(MagicMock(), MagicMock())

    assert conf.preload_app is False
    gc_disable.assert_not_called()
    openapi.assert_not_called()
    freeze.assert_not_called()
    dispose.assert_not_called()
