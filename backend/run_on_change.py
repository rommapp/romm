"""Runs a command for each batch of file changes under a folder.

Usage: python3 run_on_change.py FOLDER COMMAND [ARG ...]

Like the watchfiles CLI, except that the command gets its changes on standard input,
as a batch can outgrow an environment variable, and runs to its end unless this
process group is stopped. Changes made meanwhile are its next batch.
"""

import json
import subprocess  # trunk-ignore(bandit/B404)
import sys
from pathlib import Path
from typing import Any


def read_changes() -> list[Any]:
    """The `(event, path)` pairs this process was run for."""
    changes: list[Any] = json.load(sys.stdin)
    return changes


def run_on_change(folder: str, command: list[str]) -> None:
    """Run `command` for each batch of changes, for as long as this process lives."""
    # Imported here, as the command reads its changes through this module.
    from watchfiles import watch

    for changes in watch(Path(folder).resolve(strict=True), raise_interrupt=False):
        batch = json.dumps([(change.raw_str(), path) for change, path in changes])
        # A command that fails has logged why, and the next batch still gets its turn.
        # trunk-ignore(bandit/B603): the command is this process's own argument.
        subprocess.run(command, input=batch.encode(), check=False)


if __name__ == "__main__":
    run_on_change(sys.argv[1], sys.argv[2:])
