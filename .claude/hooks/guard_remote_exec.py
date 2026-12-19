#!/usr/bin/env python3
"""PreToolUse hook that blocks shell commands running unpinned code from the internet."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Callable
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
SEPARATORS = {";", ";;", "&", "&&", "||", "\n"}
PIPES = {"|", "|&"}
PROCESS_SUBS = {"<(", ">("}
GROUP_OPENERS = {"(", "{"} | PROCESS_SUBS
GROUP_CLOSERS = {")", "}"}
MAX_DEPTH = 4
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
    redirects: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Frame:
    """Parser state saved when a group, subshell or substitution opens."""

    words: list[str]
    redirects: list[tuple[str, str]]
    pipeline: int
    piped: bool
    host: Command | None
    backtick: bool


def strip_heredocs(text: str) -> str:
    """Drop heredoc bodies, keeping what a shell would run or expand in them."""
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
            expands = not match.group(2)
            body_lines: list[str] = []
            while i < len(lines):
                body = lines[i]
                i += 1
                if (body.lstrip("\t") if strip_tabs else body) == delimiter:
                    if runs_body:
                        out.append(body)
                    break
                body_lines.append(body)
                if runs_body:
                    out.append(body)
            if expands and not runs_body:
                # An unquoted heredoc still runs its substitutions.
                out.extend(substitution_bodies("\n".join(body_lines), quotes=False))
    return "\n".join(out)


def substitution_bodies(text: str, quotes: bool = True) -> list[str]:
    """Return the code inside each $(...) or backtick substitution the shell would run.

    Args:
        text: The shell text to scan.
        quotes: Whether single quotes protect their contents, as on a command line.
    """
    bodies: list[str] = []
    i, n = 0, len(text)
    single = double = False
    while i < n:
        c = text[i]
        if single:
            single = c != "'"
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == '"':
            double = not double
        elif c == "'" and quotes and not double:
            single = True
        elif text.startswith("$(", i):
            j = substitution_end(text, i + 2)
            bodies.append(text[i + 2 : j - 1 if j <= n else n])
            i = j
            continue
        elif c == "`":
            j = i + 1
            while j < n and text[j] != "`":
                j += 2 if text[j] == "\\" else 1
            bodies.append(text[i + 1 : j])
            i = j + 1
            continue
        i += 1
    return bodies


def substitution_end(text: str, i: int) -> int:
    """Index just past the ) closing a $( opened before i, or len(text) + 1 if unclosed."""
    depth, n = 1, len(text)
    single = double = False
    while i < n:
        c = text[i]
        if single:
            single = c != "'"
        elif c == "\\":
            i += 1
        elif text.startswith("$(", i):
            i = substitution_end(text, i + 2)
            continue
        elif c == '"':
            double = not double
        elif double:
            pass
        elif c == "'":
            single = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if not depth:
                return i + 1
        i += 1
    return n + 1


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
    redirects: list[tuple[str, str]] = []
    pipeline, piped = 0, False
    host: Command | None = None
    frames: list[Frame] = []
    pending_redirect: str | None = None

    def flush() -> None:
        nonlocal words, redirects
        if words or redirects:
            commands.append(Command(words, pipeline, piped, host, redirects=redirects))
        words, redirects = [], []

    def open_group(backtick: bool = False) -> None:
        nonlocal words, redirects
        frames.append(Frame(words, redirects, pipeline, piped, host, backtick))
        words, redirects = [], []

    def close_group() -> None:
        nonlocal words, redirects, pipeline, piped, host
        flush()
        if frames:
            frame = frames.pop()
            words, redirects = frame.words, frame.redirects
            pipeline, piped, host = frame.pipeline, frame.piped, frame.host

    for tok in tokens:
        if pending_redirect is not None:
            operator, pending_redirect = pending_redirect, None
            if not (
                tok in SEPARATORS | PIPES | GROUP_OPENERS | GROUP_CLOSERS
                or is_redirect(tok)
            ):
                redirects.append((operator, tok))
                continue
        if tok in PROCESS_SUBS:
            reader = Command(list(words), pipeline, piped, host)
            reader.argv = unwrap(reader.words)
            open_group()
            host = reader
            # The inner command of >(...) reads what the outer command writes.
            piped = piped or tok == ">("
        elif tok in {"(", "{"}:
            open_group()
        elif tok == "`":
            if frames and frames[-1].backtick:
                close_group()
            else:
                open_group(backtick=True)
        elif tok in GROUP_CLOSERS:
            close_group()
        elif tok in PIPES:
            flush()
            piped = True
        elif tok in SEPARATORS:
            flush()
            # Inside a group entered from a pipe, every command shares that stdin.
            if frames and frames[-1].piped:
                pipeline, piped = frames[-1].pipeline, True
            else:
                pipeline, piped = pipeline + 1, False
        elif tok == "$":
            continue
        elif is_redirect(tok):
            pending_redirect = tok
        else:
            words.append(tok)
    while frames:
        close_group()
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
        binary = not name.startswith("@") and os.path.exists(
            os.path.join(modules, ".bin", name)
        )
        if binary or os.path.exists(os.path.join(modules, name, "package.json")):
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
        # npx runs an installed package, which the lockfile pins, only for a bare name.
        bare = npm_name(spec) == spec
        if npm_pinned(spec) or (local_ok and bare and installed_locally(spec, cwd)):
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


# Global options that take a value, which may come before the subcommand.
GLOBAL_VALUE_OPTS: dict[str, set[str]] = {
    "npm": {"--prefix", "-w", "--workspace", "--registry", "--cache", "--userconfig"}
    | {"--globalconfig", "--loglevel"},
    "pnpm": {"-C", "--dir", "-F", "--filter", "--reporter", "--loglevel"},
    "yarn": {"--cwd"},
    "bun": {"--cwd", "-c", "--config"},
    "uv": UV_VALUE_OPTS,
    "pipx": set(),
}


# Global options that set the directory a runner looks in for installed packages.
GLOBAL_DIR_OPTS: dict[str, set[str]] = {
    "npm": {"--prefix"},
    "pnpm": {"-C", "--dir"},
    "yarn": {"--cwd"},
    "bun": {"--cwd"},
}


def skip_global_options(name: str, args: list[str], cwd: str) -> tuple[list[str], str]:
    """Drop the options before the subcommand, returning the rest and the directory they select."""
    value_opts = GLOBAL_VALUE_OPTS.get(name)
    if value_opts is None:
        return args, cwd
    dir_opts = GLOBAL_DIR_OPTS.get(name, set())
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "--":
        opt, eq, value = args[i].partition("=")
        if not eq and opt in value_opts and i + 1 < len(args):
            value = args[i + 1]
        if opt in dir_opts and (eq or i + 1 < len(args)):
            cwd = os.path.join(cwd, os.path.expanduser(value))
        i += 2 if not eq and opt in value_opts else 1
    return args[i:], cwd


def check_runner(argv: list[str], cwd: str) -> str | None:
    name = base(argv[0])
    args, cwd = skip_global_options(name, argv[1:], cwd)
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


def check(text: str, cwd: str, depth: int = 0) -> str | None:
    if depth > MAX_DEPTH:
        return "The command nests shells or substitutions too deeply to inspect."
    text = strip_heredocs(text)
    for body in substitution_bodies(text):
        reason = check(body, cwd, depth + 1)
        if reason:
            return reason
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

        for operator, target in cmd.redirects:
            if operator == "<<<" and reads_program_from_stdin(argv):
                if SUBST_DOWNLOAD_RE.search(target):
                    return (
                        f"{name} would run the output of a download. "
                        "Download the file, read it, then run it, or install a pinned release."
                    )
                reason = check(target, cwd, depth + 1)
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
