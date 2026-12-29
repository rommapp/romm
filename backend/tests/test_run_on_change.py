import json
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import run_on_change

# Appends each batch it is given to the file it is told to.
RECORDER = """
import sys, json, time
from run_on_change import read_changes
changes = read_changes()
time.sleep(0.5)
with open(sys.argv[1], "a") as log:
    log.write(json.dumps(changes) + "\\n")
sys.exit(1)
"""


def _recorded(log: Path) -> set[str]:
    if not log.exists():
        return set()
    lines = log.read_text().splitlines()
    return {Path(path).name for line in lines for _event, path in json.loads(line)}


@pytest.fixture
def watched(tmp_path: Path) -> Path:
    folder = tmp_path / "watched"
    folder.mkdir()
    return folder


@pytest.fixture
def log(tmp_path: Path, watched: Path) -> Iterator[Path]:
    log = tmp_path / "log"
    process = subprocess.Popen(
        [
            sys.executable,
            run_on_change.__file__,
            str(watched),
            *(sys.executable, "-c", RECORDER, str(log)),
        ],
        cwd=Path(run_on_change.__file__).parent,
    )
    try:
        # The watch has started once a change is recorded.
        deadline = time.monotonic() + 20
        while not _recorded(log) and time.monotonic() < deadline:
            (watched / "started").write_text(str(time.monotonic()))
            time.sleep(0.2)
        yield log
        assert process.poll() is None
    finally:
        process.kill()
        process.wait()


def test_every_change_reaches_the_command(watched: Path, log: Path):
    """A batch too big for an environment variable, then one made while it is handled."""
    names = {f"{'a' * 80}{index}" for index in range(3000)}
    for name in names:
        (watched / name).touch()
    time.sleep(0.3)
    (watched / "later").touch()

    deadline = time.monotonic() + 20
    while not names | {"later"} <= _recorded(log) and time.monotonic() < deadline:
        time.sleep(0.1)

    assert names | {"later"} <= _recorded(log)
