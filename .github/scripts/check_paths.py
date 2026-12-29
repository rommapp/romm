"""Check that the repo paths named in docs and configs still exist.

Usage: python3 .github/scripts/check_paths.py
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field

DOC_OR_CONFIG = re.compile(
    r"\.(md|ya?ml|json|toml|cfg|ini|template)$"
    r"|(^|/)(eslint[\w.]*\.config|vite\.config|vitest\.config|playwright\.config)\.[jt]s$"
)
# Lockfiles, records of past work and data files name paths this repo doesn't own.
SKIPPED = re.compile(
    r"^\.coherence/|package-lock\.json$|^frontend/(assets|public|src)/.*\.json$"
    r"|/fixtures/|/cassettes/|^\.github/ISSUE_TEMPLATE/"
)
ROOT_FOLDERS = {
    ".claude",
    ".github",
    ".trunk",
    "backend",
    "docker",
    "examples",
    "frontend",
    "scripts",
}
PATH = re.compile(
    r"(?<![\w/@.$}~:*-])(?:\./)?((?:[\w.@*-]+/)+[\w.@*-]*)(?![\w<{\[…]|\$\{)"
)
MODULE_ENDINGS = ("", ".ts", ".js", ".vue", ".py", ".d.ts", "/index.ts")


@dataclass(frozen=True)
class Scope:
    """The folders a doc's short paths start from, and the first names that mark one."""

    bases: tuple[str, ...]
    starts: frozenset[str]


FRONTEND = Scope(("frontend", "frontend/src"), frozenset({"src", "app", "lib"}))
# Workflow steps and root docs often run commands from inside one of the stacks.
ANYWHERE = Scope(("frontend", "backend"), frozenset())


def scope_of(doc: str) -> Scope:
    if doc.startswith(("frontend/", ".claude/skills/frontend-")):
        return FRONTEND
    return ANYWHERE


@dataclass
class Tree:
    files: set[str]
    folders: set[str] = field(init=False)

    def __post_init__(self) -> None:
        self.folders = set()
        for file in self.files:
            while file := os.path.dirname(file):
                self.folders.add(file)

    def has(self, path: str) -> bool:
        if "*" in path:
            pattern = glob_pattern(path)
            return any(pattern.fullmatch(p) for p in self.files | self.folders)
        return path in self.folders or any(
            path + ending in self.files for ending in MODULE_ENDINGS
        )


def glob_pattern(glob: str) -> re.Pattern[str]:
    parts = re.split(r"(\*\*/|\*\*|\*)", glob)
    regex = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    return re.compile("".join(regex.get(part, re.escape(part)) for part in parts))


@dataclass(frozen=True)
class Missing:
    doc: str
    line: int
    path: str
    candidates: tuple[str, ...]


def named_paths(line: str) -> Iterator[str]:
    # Config regexes escape their dots.
    line = re.sub(r"\\+\.", ".", line)
    for match in PATH.finditer(line):
        path = match[1].rstrip("./")
        # An action pinned as owner/repo@sha isn't a path.
        if "/" in path and "@" not in path:
            yield path


def missing_paths(doc: str, text: str, tree: Tree) -> list[Missing]:
    """List the paths in a doc that no tracked file or folder has.

    Args:
        doc: The doc's path from the repo root.
        text: The doc's content.
        tree: The repo's tracked files and folders.
    """
    scope = scope_of(doc)
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        for path in named_paths(line):
            start = path.split("/")[0]
            if start not in ROOT_FOLDERS and start not in scope.starts:
                continue
            bases = ("", *scope.bases, os.path.dirname(doc))
            candidates = tuple(
                dict.fromkeys(os.path.normpath(os.path.join(b, path)) for b in bases)
            )
            if not any(tree.has(candidate) for candidate in candidates):
                found.append(Missing(doc, number, path, candidates))
    return found


def ignored(paths: set[str]) -> set[str]:
    """Return the paths git ignores, such as build output and installed packages."""
    result = subprocess.run(  # nosec B603 B607
        ["git", "check-ignore", "--stdin"],
        input="\n".join(sorted(paths)),
        capture_output=True,
        text=True,
    )
    return set(result.stdout.splitlines())


def main() -> int:
    listed = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z"], capture_output=True, text=True, check=True
    )
    tree = Tree(set(filter(None, listed.stdout.split("\0"))))
    found = []
    for doc in sorted(tree.files):
        if DOC_OR_CONFIG.search(doc) and not SKIPPED.search(doc):
            with open(doc, encoding="utf-8") as file:
                found += missing_paths(doc, file.read(), tree)
    skip = ignored({path for item in found for path in item.candidates})
    stale = [item for item in found if not skip.intersection(item.candidates)]
    for item in stale:
        print(f"{item.doc}:{item.line}: {item.path} doesn't exist", file=sys.stderr)
    if not stale:
        print("Every path named in docs and configs exists.")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
