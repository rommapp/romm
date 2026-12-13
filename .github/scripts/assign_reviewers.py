"""Request reviews on a pull request from the people `owners.yaml` names for its changes."""

from __future__ import annotations

import json
import os

# trunk-ignore(bandit/B404)
import subprocess
import sys
import urllib.error
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from vouch import GitHub, verdict

OWNERS_YAML = "owners-yaml==0.3.0"
# Skip an owner below both thresholds, unless no owner reaches either one.
SUBSTANTIVE_LINES = 10
SUBSTANTIVE_FILES = 3
MAX_REVIEWERS = 2
SKIPPED_STATUSES = frozenset({"generated", "vendored"})
# GitHub lists at most 3000 changed files.
PER_PAGE = 100
MAX_FILE_PAGES = 30

USAGE = """usage: assign_reviewers.py assign | lint [OWNERS-YAML LINT ARGS...]

assign  request reviews on the event's pull request
lint    run the pinned owners-yaml linter over the repository"""


@dataclass(frozen=True)
class ChangedFile:
    path: str
    lines: int


@dataclass
class Footprint:
    login: str
    files: int = 0
    lines: int = 0

    @property
    def substantive(self) -> bool:
        return self.lines >= SUBSTANTIVE_LINES or self.files >= SUBSTANTIVE_FILES


def changed_files(gh: GitHub, number: int) -> list[ChangedFile]:
    files: list[ChangedFile] = []
    for page in range(1, MAX_FILE_PAGES + 1):
        batch = gh.request(
            "GET",
            gh.repo_path(f"/pulls/{number}/files?per_page={PER_PAGE}&page={page}"),
        )
        files.extend(ChangedFile(f["filename"], f.get("changes") or 0) for f in batch)
        if len(batch) < PER_PAGE:
            break
    return files


def resolve(paths: Iterable[str]) -> dict[str, Any]:
    """Resolve each path against the checked-out `owners.yaml` files."""
    # The workflow checks out the default branch, so a PR can't reroute its own review.
    # The resolver and its unpinned dependencies run without the write token.
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    # trunk-ignore(bandit/B603,bandit/B607)
    result = subprocess.run(
        ["uvx", "--from", OWNERS_YAML, "python", "-I", "-m", "owners_yaml"],
        input="\n".join(paths),
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    resolutions: dict[str, Any] = json.loads(result.stdout)
    return resolutions


def reviewer_for(
    owners: list[str], author: str, refused: Collection[str] = ()
) -> str | None:
    """Return the first person among `owners` who is neither the author nor refused."""
    excluded = {author.lower(), *(login.lower() for login in refused)}
    for owner in owners:
        # A bare name is a team slug; RomM routes reviews to people only.
        if owner.startswith("@") and owner[1:].lower() not in excluded:
            return owner[1:]
    return None


def footprints(
    files: list[ChangedFile],
    resolutions: dict[str, Any],
    author: str,
    refused: Collection[str] = (),
) -> list[Footprint]:
    by_login: dict[str, Footprint] = {}
    for changed in files:
        resolution = resolutions.get(changed.path)
        if not resolution:
            continue
        is_ownership_file = changed.path.rsplit("/", 1)[-1] == "owners.yaml"
        if resolution["status"] in SKIPPED_STATUSES and not is_ownership_file:
            continue
        login = reviewer_for(resolution["owners"], author, refused)
        if login is None:
            continue
        footprint = by_login.setdefault(login.lower(), Footprint(login))
        footprint.files += 1
        footprint.lines += changed.lines
    return sorted(by_login.values(), key=lambda f: (-f.lines, -f.files, f.login))


def choose(found: list[Footprint]) -> tuple[list[Footprint], list[Footprint]]:
    """Split footprints, largest first, into requested and skipped reviewers."""
    requested = ([f for f in found if f.substantive] or found[:1])[:MAX_REVIEWERS]
    skipped = [f for f in found if f not in requested]
    return requested, skipped


def request_reviews(gh: GitHub, number: int, logins: list[str]) -> list[str]:
    """Request each reviewer and return the logins GitHub refused."""
    path = gh.repo_path(f"/pulls/{number}/requested_reviewers")
    refused: list[str] = []
    # Request one login per call, since GitHub rejects the whole batch if any login lacks access.
    for login in logins:
        try:
            gh.request("POST", path, {"reviewers": [login]})
        except urllib.error.HTTPError as error:
            if error.code != 422:
                raise
            refused.append(login)
    return refused


def summary(
    requested: list[Footprint], skipped: list[Footprint], refused: list[Footprint]
) -> str:
    def row(f: Footprint, outcome: str) -> str:
        return f"| @{f.login} | {f.files} | {f.lines} | {outcome} |"

    lines = [
        "### Reviewers from owners.yaml",
        "",
        "| Owner | Files | Lines | Outcome |",
        "| --- | --- | --- | --- |",
    ]
    lines += [row(f, "requested") for f in requested]
    lines += [row(f, "refused by GitHub") for f in refused]
    lines += [row(f, "skipped") for f in skipped]
    return "\n".join(lines) + "\n"


def assign(gh: GitHub, pull: dict[str, Any]) -> None:
    number = pull["number"]
    author = pull["user"]["login"]
    files = changed_files(gh, number)
    resolutions = resolve(f.path for f in files)
    granted: dict[str, Footprint] = {}
    refused: dict[str, Footprint] = {}
    skipped: list[Footprint] = []
    # A refused owner's files go to the next owner of each path, as the author's files do.
    while found := footprints(files, resolutions, author, refused.keys()):
        chosen, skipped = choose(found)
        fresh = [f.login for f in chosen if f.login.lower() not in granted]
        denied = request_reviews(gh, number, fresh)
        for f in chosen:
            if f.login in denied:
                refused[f.login.lower()] = f
            else:
                granted[f.login.lower()] = f
        if not denied:
            break
    if not granted and not refused:
        print("No owner other than the author owns these changes")
        return
    skipped = [f for f in skipped if f.login.lower() not in granted]
    report = summary(list(granted.values()), skipped, list(refused.values()))
    print(report)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(report)


def author_allowed(gh: GitHub, event: dict[str, Any]) -> bool:
    """Return whether vouch-check-pr keeps the PR open, so a PR it closes requests no reviews."""
    pull = event["pull_request"]
    author = pull["user"]["login"]
    vouch_list, _ = gh.load_list(event["repository"]["default_branch"])
    result = verdict(
        vouch_list,
        author,
        is_bot=pull["user"].get("type") == "Bot",
        association=pull.get("author_association", "NONE"),
        has_write=lambda: gh.has_write(author),
    )
    return result == "allow"


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "lint":
        # trunk-ignore(bandit/B603,bandit/B607)
        return subprocess.call(["uvx", OWNERS_YAML, "lint", *argv[2:]])
    if len(argv) != 2 or argv[1] != "assign":
        print(USAGE, file=sys.stderr)
        return 2

    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as handle:
        event = json.load(handle)
    gh = GitHub(os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"])
    # A PR that got as far as ready_for_review already passed the vouch check.
    if event["action"] == "opened" and not author_allowed(gh, event):
        print(
            "No reviews requested: the author is not vouched, so vouch-check-pr closes this PR"
        )
        return 0
    assign(gh, event["pull_request"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
