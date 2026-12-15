#!/usr/bin/env python3
"""PreToolUse hook: refuse shell commands that run unpinned code from the internet.

Blocks piping a download into a shell or interpreter (curl | sh, bash <(curl ...),
sh -c "$(curl ...)") and package runners (npx, npm exec, pnpm dlx, pnpx, yarn dlx,
bunx, uvx, uv tool run, pipx run) given a package without an exact version.
npx and bunx may still run a binary already installed in node_modules, since the
lockfile pins it. Exit code 2 blocks the call and shows stderr to Claude.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

DOWNLOADERS = {"curl", "wget", "fetch", "http", "https", "xh", "aria2c"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "ash", "busybox"}
INTERPRETERS = {
    "python",
    "python2",
    "python3",
    "node",
    "deno",
    "bun",
    "perl",
    "ruby",
    "php",
    "pwsh",
    "powershell",
}
SOURCE_BUILTINS = {"source", "."}
SEPARATORS = {";", ";;", "&", "&&", "||", "\n", "(", ")", "`", "$", "{", "}"}
PIPES = {"|", "|&"}
PROCESS_SUBS = {"<(", ">("}
KEYWORDS = {"!", "then", "do", "else", "elif", "if", "while", "until", "time"}
# Wrapper commands, with the options of each that take a value.
WRAPPERS: dict[str, set[str]] = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir"},
    "command": set(),
    "builtin": set(),
    "exec": {"-a"},
    "nohup": set(),
    "nice": {"-n", "--adjustment"},
    "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args"},
    "caffeinate": {"-t", "-w"},
}
TIMEOUT_VALUE_OPTS = {"-s", "-k", "--signal", "--kill-after"}

ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
NPM_EXACT_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
NPM_SPEC_RE = re.compile(r"^(?P<name>@[^/@\s]+/[^@\s]+|[^@\s]+)(?:@(?P<version>.+))?$")
PY_SPEC_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?"
    r"(?:\s*(?P<op>===|==|@)\s*(?P<version>.+))?$"
)
PY_EXACT_RE = re.compile(r"^v?\d[0-9A-Za-z.+!_-]*$")
GIT_SHA_RE = re.compile(r"(?:@|#)[0-9a-f]{7,40}$")
SUBST_DOWNLOAD_RE = re.compile(
    r"(?:\$\(|`|<\()\s*(?:sudo\s+)?(?:" + "|".join(sorted(DOWNLOADERS)) + r")\b"
)
# Used only when the command cannot be tokenized.
RAW_PIPE_RE = re.compile(
    r"\b(?:" + "|".join(sorted(DOWNLOADERS)) + r")\b[^|;&\n]*\|\s*(?:sudo\s+)?"
    r"(?:" + "|".join(sorted(SHELLS | INTERPRETERS)) + r")\b"
)
RAW_RUNNER_RE = re.compile(
    r"(?:^|[;&|(\s])(?:npx|pnpx|bunx|uvx|(?:pnpm|yarn)\s+dlx|uv\s+tool\s+run|pipx\s+run)\s"
)
HEREDOC_RE = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


@dataclass
class Command:
    words: list[str]
    pipeline: int
    piped: bool
    procsub_host: Command | None = None
    argv: list[str] = field(default_factory=list)


def strip_heredocs(text: str) -> str:
    """Drop heredoc bodies, unless the line feeds them to a shell or eval."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for match in HEREDOC_RE.finditer(line):
            before = shlex_words(line[: match.start()])
            runs_body = any(base(w) in SHELLS | {"eval"} for w in before)
            strip_tabs, delimiter = match.group(1) == "-", match.group(3)
            while i < len(lines):
                body = lines[i]
                i += 1
                if (body.lstrip("\t") if strip_tabs else body) == delimiter:
                    if runs_body:
                        out.append(body)
                    break
                if runs_body:
                    out.append(body)
    return "\n".join(out)


def shlex_words(text: str) -> list[str]:
    try:
        return shlex.split(text, comments=False)
    except ValueError:
        return text.split()


def tokenize(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens: list[str] = []
    for tok in lexer:
        # A backtick glued to a word, as in `curl x`, opens or closes a substitution.
        if len(tok) > 1 and "`" in tok and tok.strip("`"):
            if tok.startswith("`"):
                tokens.append("`")
            tokens.append(tok.strip("`"))
            if tok.endswith("`"):
                tokens.append("`")
        else:
            tokens.append(tok)
    return tokens


def is_redirect(tok: str) -> bool:
    return bool(tok) and set(tok) <= set("<>&") and ("<" in tok or ">" in tok)


def split_commands(tokens: list[str]) -> list[Command]:
    commands: list[Command] = []
    words: list[str] = []
    pipeline, piped = 0, False
    host: Command | None = None
    skip_next = False

    def flush() -> Command | None:
        nonlocal words
        if not words:
            return None
        cmd = Command(words, pipeline, piped, host)
        commands.append(cmd)
        words = []
        return cmd

    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if tok in PROCESS_SUBS:
            # The words so far form the command that reads the substitution.
            host = flush()
            continue
        if tok in PIPES:
            flush()
            piped = True
            continue
        if tok in SEPARATORS:
            flush()
            pipeline += 1
            piped = False
            host = None
            continue
        if is_redirect(tok):
            skip_next = True
            continue
        words.append(tok)
    flush()
    return commands


def base(word: str) -> str:
    return os.path.basename(word)


def unwrap(words: list[str]) -> list[str]:
    """Strip assignments, keywords and wrapper commands down to the real argv."""
    i = 0
    while i < len(words):
        word = words[i]
        name = base(word)
        if ASSIGNMENT_RE.match(word) or word in KEYWORDS:
            i += 1
        elif name in WRAPPERS:
            i += 1
            value_opts = WRAPPERS[name]
            while i < len(words) and (
                words[i].startswith("-")
                or (name == "env" and ASSIGNMENT_RE.match(words[i]))
            ):
                i += 2 if words[i] in value_opts else 1
        elif name == "timeout":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in TIMEOUT_VALUE_OPTS else 1
            i += 1
        else:
            break
    return words[i:]


def npm_pinned(spec: str) -> bool:
    if spec.startswith((".", "/", "~", "file:")):
        return True
    if spec.startswith(("git+", "git:", "github:", "gitlab:", "bitbucket:")):
        return bool(GIT_SHA_RE.search(spec))
    if "://" in spec:
        return False
    match = NPM_SPEC_RE.match(spec)
    return bool(
        match and match.group("version") and NPM_EXACT_RE.match(match.group("version"))
    )


def py_pinned(spec: str) -> bool:
    if spec.startswith((".", "/", "~", "file:")):
        return True
    if spec.startswith("git+") or "@ git+" in spec:
        return bool(GIT_SHA_RE.search(spec))
    if "://" in spec:
        return False
    match = PY_SPEC_RE.match(spec)
    if not match or not match.group("version"):
        return False
    version = match.group("version")
    return bool(PY_EXACT_RE.match(version)) and not any(c in version for c in "*,;<>~^")


def npm_name(spec: str) -> str:
    match = NPM_SPEC_RE.match(spec)
    return match.group("name") if match else spec


def installed_locally(name: str, cwd: str) -> bool:
    """True when node_modules above cwd already holds this package or binary."""
    directory = os.path.abspath(cwd)
    while True:
        modules = os.path.join(directory, "node_modules")
        if os.path.exists(os.path.join(modules, ".bin", name.split("/")[-1])) or (
            os.path.exists(os.path.join(modules, name, "package.json"))
        ):
            return True
        parent = os.path.dirname(directory)
        if parent == directory:
            return False
        directory = parent


@dataclass
class RunnerArgs:
    packages: list[str]
    flags: set[str]


def parse_runner(
    args: list[str], value_opts: set[str], package_opts: set[str]
) -> RunnerArgs:
    """Collect package specs from package options, or the first positional when there are none."""
    packages: list[str] = []
    flags: set[str] = set()
    positional: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            if positional is None and i + 1 < len(args):
                positional = args[i + 1]
            break
        opt, eq, value = arg.partition("=")
        if arg.startswith("-") and eq:
            if opt in package_opts:
                packages.append(value)
            flags.add(opt)
            i += 1
        elif arg in package_opts or arg in value_opts:
            if arg in package_opts and i + 1 < len(args):
                packages.append(args[i + 1])
            flags.add(arg)
            i += 2
        elif arg.startswith("-") and arg != "-":
            flags.add(arg)
            i += 1
        else:
            positional = arg
            break
    if not packages and positional is not None:
        packages.append(positional)
    return RunnerArgs(packages, flags)


NPX_VALUE_OPTS = {
    "-c",
    "--call",
    "--prefix",
    "-w",
    "--workspace",
    "--registry",
    "--cache",
    "--userconfig",
    "--node-options",
}
UV_VALUE_OPTS = {
    "--python",
    "-p",
    "--index",
    "--default-index",
    "--index-url",
    "-i",
    "--extra-index-url",
    "--find-links",
    "-f",
    "--constraints",
    "-c",
    "--overrides",
    "--build-constraints",
    "-b",
    "--cache-dir",
    "--config-file",
    "--directory",
    "--project",
    "--color",
    "--env-file",
    "--refresh-package",
    "--reinstall-package",
    "--upgrade-package",
    "-P",
    "--resolution",
    "--prerelease",
    "--index-strategy",
    "--keyring-provider",
    "--exclude-newer",
    "--link-mode",
    "--config-setting",
    "-C",
    "--python-platform",
    "--allow-insecure-host",
    "--with-editable",
    "--with-requirements",
}


def check_npx(tool: str, args: list[str], cwd: str, local_ok: bool) -> str | None:
    parsed = parse_runner(args, NPX_VALUE_OPTS, {"-p", "--package"})
    if parsed.flags & {"--no", "--no-install", "--offline"}:
        return None
    for spec in parsed.packages:
        if npm_pinned(spec) or (local_ok and installed_locally(npm_name(spec), cwd)):
            continue
        return (
            f"{tool} would fetch '{spec}' at whatever version the registry serves. "
            f"Pin an exact version ({npm_name(spec)}@1.2.3) or add it to package.json."
        )
    return None


def check_dlx(tool: str, args: list[str]) -> str | None:
    parsed = parse_runner(
        args, {"-C", "--dir", "--reporter", "--allow-build"}, {"-p", "--package"}
    )
    for spec in parsed.packages:
        if not npm_pinned(spec):
            return (
                f"{tool} would fetch '{spec}' at whatever version the registry serves. "
                f"Pin an exact version ({npm_name(spec)}@1.2.3)."
            )
    return None


def check_uvx(tool: str, args: list[str]) -> str | None:
    parsed = parse_runner(args, UV_VALUE_OPTS | {"--with", "-w"}, {"--from"})
    extras = values_of(args, {"--with", "-w"})
    for spec in parsed.packages + extras:
        if not py_pinned(spec):
            return (
                f"{tool} would install '{spec}' at whatever version the index serves. "
                f"Pin an exact version ({spec.split('@')[0].split('==')[0]}==1.2.3, or "
                "--from pkg==1.2.3)."
            )
    return None


def check_pipx(args: list[str]) -> str | None:
    parsed = parse_runner(
        args, {"--python", "--pip-args", "--index-url", "-i"}, {"--spec"}
    )
    for spec in parsed.packages:
        if not py_pinned(spec):
            return (
                f"pipx run would install '{spec}' at whatever version the index serves. "
                "Pin an exact version (--spec pkg==1.2.3)."
            )
    return None


def values_of(args: list[str], opts: set[str]) -> list[str]:
    values: list[str] = []
    for i, arg in enumerate(args):
        opt, eq, value = arg.partition("=")
        if eq and opt in opts:
            values.append(value)
        elif arg in opts and i + 1 < len(args):
            values.append(args[i + 1])
    return values


def check_runner(argv: list[str], cwd: str) -> str | None:
    name, args = base(argv[0]), argv[1:]
    first = args[0] if args else ""
    if name == "npx":
        return check_npx("npx", args, cwd, local_ok=True)
    if name == "npm" and first in {"exec", "x"}:
        return check_npx(f"npm {first}", args[1:], cwd, local_ok=True)
    if name == "bunx" or (name == "bun" and first == "x"):
        return check_npx(
            "bunx", args if name == "bunx" else args[1:], cwd, local_ok=True
        )
    if name == "pnpx":
        return check_dlx("pnpx", args)
    if name in {"pnpm", "yarn"} and first == "dlx":
        return check_dlx(f"{name} dlx", args[1:])
    if name == "uvx":
        return check_uvx("uvx", args)
    if name == "uv" and args[:2] == ["tool", "run"]:
        return check_uvx("uv tool run", args[2:])
    if name == "pipx" and first == "run":
        return check_pipx(args[1:])
    return None


def reads_program_from_stdin(argv: list[str]) -> bool:
    """True for a shell or interpreter given no script, or told to read stdin."""
    name = base(argv[0])
    if name not in SHELLS | INTERPRETERS:
        return False
    if name == "busybox":
        argv = argv[1:]
        if not argv or base(argv[0]) not in SHELLS:
            return False
    code_flags = {
        "-c",
        "-e",
        "-m",
        "-r",
        "--eval",
        "--command",
        "-Command",
        "-File",
        "run",
    }
    for arg in argv[1:]:
        if arg in {"-", "-s"}:
            return True
        if arg in code_flags or not arg.startswith("-"):
            return False
    return True


def inline_code(argv: list[str]) -> list[str]:
    """The code a shell -c, an interpreter -c/-e, or eval would run."""
    name = base(argv[0])
    if name == "eval":
        return [" ".join(argv[1:])]
    if name not in SHELLS | INTERPRETERS:
        return []
    flags = {"-c", "-e", "--eval", "--command", "-Command"}
    return [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg in flags]


def substitutions(word: str) -> Iterable[str]:
    for marker in ("$(", "`", "<("):
        index = word.find(marker)
        if index != -1:
            yield word[index:]


def check(text: str, cwd: str, depth: int = 0) -> str | None:
    if depth > 4:
        return None
    text = strip_heredocs(text)
    try:
        tokens = tokenize(text)
    except ValueError:
        return check_raw(text)

    commands = split_commands(tokens)
    for cmd in commands:
        cmd.argv = unwrap(cmd.words)

    for index, cmd in enumerate(commands):
        argv = cmd.argv
        if not argv:
            continue
        name = base(argv[0])
        if name == "cd" and len(argv) > 1 and argv[1] != "-":
            cwd = os.path.join(cwd, os.path.expanduser(argv[1]))
            continue

        reason = check_runner(argv, cwd)
        if reason:
            return reason

        if cmd.piped and reads_program_from_stdin(argv):
            upstream = [
                c for c in commands[:index] if c.pipeline == cmd.pipeline and c.argv
            ]
            if any(base(c.argv[0]) in DOWNLOADERS for c in upstream):
                return (
                    f"Piping a download into {name} runs unreviewed code from the internet. "
                    "Download the file, read it, then run it, or install a pinned release."
                )

        host = cmd.procsub_host
        if host and host.argv and name in DOWNLOADERS:
            host_name = base(host.argv[0])
            if host_name in SHELLS | INTERPRETERS | SOURCE_BUILTINS:
                return (
                    f"{host_name} <({name} ...) runs unreviewed code from the internet. "
                    "Download the file, read it, then run it, or install a pinned release."
                )

        for code in inline_code(argv):
            if SUBST_DOWNLOAD_RE.search(code):
                return (
                    f"{name} would run the output of a download. "
                    "Download the file, read it, then run it, or install a pinned release."
                )
            reason = check(code, cwd, depth + 1)
            if reason:
                return reason

        for word in argv:
            for nested in substitutions(word):
                reason = check(nested, cwd, depth + 1)
                if reason:
                    return reason
    return None


def check_raw(text: str) -> str | None:
    if RAW_PIPE_RE.search(text) or SUBST_DOWNLOAD_RE.search(text):
        return "This command seems to run a download in a shell. Download, read, then run it."
    if RAW_RUNNER_RE.search(text):
        return "This command could not be parsed and seems to use a package runner. Quote it fully."
    return None


def main(stdin: Callable[[], str] = sys.stdin.read) -> int:
    try:
        payload = json.loads(stdin())
    except json.JSONDecodeError:
        return 0
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0
    cwd = payload.get("cwd") or os.getcwd()
    try:
        reason = check(command, cwd)
    except (
        Exception
    ) as error:  # noqa: BLE001 - fail closed, never let a bug wave a command through
        reason = f"guard_remote_exec.py failed on this command ({error!r})."
    if reason:
        print(
            f"Blocked by .claude/hooks/guard_remote_exec.py: {reason}", file=sys.stderr
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
