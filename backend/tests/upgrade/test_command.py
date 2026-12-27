import sys

import pytest

from upgrade import __main__ as command
from upgrade.engine import Engine


@pytest.fixture
def run(engine: Engine, mocker):
    mocker.patch.object(sys, "argv", ["upgrade"])
    mocker.patch.object(command, "build_engine", return_value=engine)
    mocker.patch.object(command, "unify_logger")

    def run_with(error: Exception) -> int:
        mocker.patch.object(command, "_run", side_effect=error)
        return command.main()

    return run_with


def test_a_refusal_by_the_database_is_told_in_a_sentence(run, engine: Engine, mocker):
    told = mocker.patch.object(command.log, "critical")
    driver = engine.engine.dialect.loaded_dbapi
    assert run(driver.Error("permission denied for roms")) == 1
    assert "permission denied for roms" in told.call_args.args[0]


def test_a_bug_is_not_passed_off_as_the_databases(run):
    with pytest.raises(KeyError):
        run(KeyError("a bug"))
