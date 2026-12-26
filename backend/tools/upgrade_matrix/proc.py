"""Subprocess helpers."""

import re
import subprocess  # nosec B404
from pathlib import Path

ERROR_LINE = re.compile(r"^\S*(Error|Exception)\b.*:|^ERROR|^\[SQL")


class CommandFailed(RuntimeError):
    """A helper command exited non-zero."""


def summary(output: str) -> str:
    """The lines naming the first and last errors, or the end of an output that names none."""
    lines = [line[:400] for line in output.splitlines() if ERROR_LINE.search(line)]
    return "\n".join(dict.fromkeys(lines[:2] + lines[-2:])) or output[-1500:]


def run(
    args: list[str],
    *,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float | None = 1800,
) -> str:
    """Run a command and return its stdout, raising with its output on failure."""
    result = subprocess.run(  # nosec B603
        args,
        input=stdin,
        capture_output=True,
        env=env,
        cwd=cwd,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        output = (result.stderr + result.stdout).decode(errors="replace")
        raise CommandFailed(f"{args[0]} exited {result.returncode}: {summary(output)}")
    return result.stdout.decode(errors="replace")
