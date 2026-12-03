import gc
import importlib.util
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import main
import pytest

from handler.database import base_handler

GUNICORN_CONF = Path(__file__).parents[2] / "docker" / "gunicorn" / "gunicorn.conf.py"


@pytest.fixture
def conf(mocker) -> ModuleType:
    # Loading the config turns the GC off, which must not leak into the test run.
    disable = mocker.patch.object(gc, "disable")
    spec = importlib.util.spec_from_file_location("gunicorn_conf", GUNICORN_CONF)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    disable.assert_called_once_with()
    return module


def test_when_ready_builds_the_schema_before_freezing(conf, mocker):
    calls = MagicMock()
    mocker.patch.object(main.app, "openapi", calls.openapi)
    mocker.patch.object(gc, "freeze", calls.freeze)
    mocker.patch.object(gc, "enable", calls.enable)

    conf.when_ready(MagicMock())

    assert [name for name, *_ in calls.mock_calls] == ["openapi", "freeze", "enable"]


def test_post_fork_drops_inherited_pool_connections_without_closing(conf, mocker):
    dispose = mocker.patch.object(base_handler.sync_engine, "dispose")

    conf.post_fork(MagicMock(), MagicMock())

    dispose.assert_called_once_with(close=False)
