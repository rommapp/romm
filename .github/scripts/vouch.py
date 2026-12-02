"""Enforce and manage the vouch list in `.github/VOUCHED.td`.

Every command reads the GitHub event payload from GITHUB_EVENT_PATH.

    python3 .github/scripts/vouch.py check-pr      # close PRs from unvouched or denounced authors
    python3 .github/scripts/vouch.py check-issue   # close issues from denounced authors
    python3 .github/scripts/vouch.py manage        # apply !vouch, !unvouch and !denounce comments
    python3 .github/scripts/vouch.py validate PATH # fail when the list is malformed or unsorted

Stdlib only, so the workflows run it with the runner's python3 and no install step.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Literal, cast

API_URL = "https://api.github.com"
LIST_PATH = ".github/VOUCHED.td"
PENDING_BRANCH = "vouch/updates"
VOUCH_REQUEST_TYPE = "Vouch request"
VOUCH_REQUEST_TEMPLATE = "vouch_request.yml"

TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
MANAGER_PERMISSIONS = frozenset({"admin", "write"})

# GitHub logins: alphanumerics and single hyphens, at most 39 characters.
HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
COMMAND_RE = re.compile(
    r"^!(?P<keyword>vouch|unvouch|denounce)(?:[ \t]+@(?P<user>\S+))?(?:[ \t]+(?P<reason>.+))?$"
)

Keyword = Literal["vouch", "unvouch", "denounce"]
Status = Literal["vouched", "denounced"]
Verdict = Literal["allow", "unvouched", "denounced"]


@dataclass(frozen=True)
class Entry:
    handle: str
    platform: str | None = None
    denounced: bool = False
    note: str = ""

    @property
    def key(self) -> str:
        return self.handle.lower()

    @property
    def is_github(self) -> bool:
        return self.platform in (None, "github")

    def render(self) -> str:
        prefix = "-" if self.denounced else ""
        platform = f"{self.platform}:" if self.platform else ""
        note = f" {self.note}" if self.note else ""
        return f"{prefix}{platform}{self.handle}{note}"


def parse_entry(line: str) -> Entry:
    token, _, note = line.strip().partition(" ")
    denounced = token.startswith("-")
    token = token.removeprefix("-")
    platform, sep, handle = token.partition(":")
    if not sep:
        platform, handle = "", platform
    if not HANDLE_RE.match(handle):
        raise ValueError(f"invalid handle in {LIST_PATH}: {line!r}")
    return Entry(handle, platform or None, denounced, note.strip())


class VouchList:
    """The list file: a comment header, then one entry per line, sorted by handle."""

    def __init__(self, header: list[str], entries: list[Entry]) -> None:
        self.header = header
        self.entries = entries

    @classmethod
    def parse(cls, text: str) -> VouchList:
        header: list[str] = []
        entries: list[Entry] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                if not entries:
                    header.append(line.rstrip())
                continue
            entries.append(parse_entry(stripped))
        return cls(header, entries)

    def render(self) -> str:
        ordered = sorted(self.entries, key=lambda e: (e.key, e.platform or ""))
        return "\n".join([*self.header, *(e.render() for e in ordered)]) + "\n"

    def status(self, login: str) -> Status | None:
        for entry in self.entries:
            if entry.is_github and entry.key == login.lower():
                return "denounced" if entry.denounced else "vouched"
        return None

    def remove(self, login: str) -> bool:
        kept = [e for e in self.entries if not (e.is_github and e.key == login.lower())]
        removed = len(kept) != len(self.entries)
        self.entries = kept
        return removed

    def set(self, login: str, *, denounced: bool, note: str = "") -> None:
        self.remove(login)
        self.entries.append(Entry(login, None, denounced, note))


@dataclass(frozen=True)
class Command:
    keyword: Keyword
    user: str | None
    reason: str


def parse_command(body: str) -> Command | None:
    """Read a command from the first line of a comment, ignoring any text below it."""
    first_line = body.strip().splitlines()[0].strip() if body.strip() else ""
    match = COMMAND_RE.match(first_line)
    if not match:
        return None
    user = match["user"]
    if user is not None and not HANDLE_RE.match(user):
        return None
    keyword = cast(Keyword, match["keyword"])
    return Command(keyword, user, (match["reason"] or "").strip())


def apply_command(vouch_list: VouchList, command: Command, target: str) -> str | None:
    """Apply a command and describe the change, or return None when nothing changed."""
    current = vouch_list.status(target)
    if command.keyword == "vouch":
        if current == "vouched":
            return None
        vouch_list.set(target, denounced=False)
        return f"vouch for {target}"
    if command.keyword == "unvouch":
        if current is None:
            return None
        vouch_list.remove(target)
        return f"remove {target}"
    if current == "denounced":
        return None
    vouch_list.set(target, denounced=True, note=command.reason)
    return f"denounce {target}"


def verdict(
    vouch_list: VouchList,
    login: str,
    *,
    is_bot: bool,
    association: str,
    has_write: bool,
) -> Verdict:
    status = vouch_list.status(login)
    if (
        status == "vouched"
        or is_bot
        or association in TRUSTED_ASSOCIATIONS
        or has_write
    ):
        return "allow"
    return "denounced" if status == "denounced" else "unvouched"


def pending_pr_body(changes: list[str], closes: list[int]) -> str:
    parts = [
        f"Applies maintainer `!vouch`, `!unvouch` and `!denounce` comments to `{LIST_PATH}`."
        " Each change takes effect once this PR is merged.",
        "\n".join(f"- {line}" for line in changes),
    ]
    if closes:
        parts.append("\n".join(f"Closes #{number}" for number in closes))
    parts.append(
        "> [!NOTE]\n"
        "> The workflow token can't trigger other workflows, so CI hasn't run on this PR."
        " Close and reopen it to run the required checks before merging."
    )
    return "\n\n".join(parts) + "\n"


def parse_pending_pr_body(body: str) -> tuple[list[str], list[int]]:
    changes = [line[2:] for line in body.splitlines() if line.startswith("- ")]
    closes = [int(m[1]) for m in re.finditer(r"^Closes #(\d+)$", body, re.MULTILINE)]
    return changes, closes


class GitHub:
    def __init__(self, token: str, repo: str) -> None:
        self.token = token
        self.repo = repo

    def request(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{API_URL}{path}", data=data, method=method)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        # The URL always starts with API_URL, so no other scheme can reach urlopen.
        # trunk-ignore(bandit/B310)
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def repo_path(self, path: str) -> str:
        return f"/repos/{self.repo}{path}"

    def has_write(self, login: str) -> bool:
        try:
            result = self.request(
                "GET", self.repo_path(f"/collaborators/{login}/permission")
            )
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            raise
        return result.get("permission") in MANAGER_PERMISSIONS

    def load_list(self, ref: str) -> tuple[VouchList, str]:
        result = self.request(
            "GET",
            self.repo_path(f"/contents/{LIST_PATH}?ref={urllib.parse.quote(ref)}"),
        )
        text = base64.b64decode(result["content"]).decode()
        return VouchList.parse(text), result["sha"]

    def comment(self, number: int, body: str) -> None:
        self.request(
            "POST", self.repo_path(f"/issues/{number}/comments"), {"body": body}
        )

    def close(self, number: int) -> None:
        self.request(
            "PATCH",
            self.repo_path(f"/issues/{number}"),
            {"state": "closed", "state_reason": "not_planned"},
        )


def server_url() -> str:
    return os.environ.get("GITHUB_SERVER_URL", "https://github.com")


def unvouched_message(repo: str) -> str:
    base = f"{server_url()}/{repo}"
    return (
        "Thanks for your interest in contributing to RomM! Pull requests are only accepted"
        " from vouched contributors, so this one was closed automatically.\n\n"
        f"To get vouched, open a [vouch request]({base}/issues/new?template={VOUCH_REQUEST_TEMPLATE})"
        " describing what you want to change and why. Once a maintainer vouches for you,"
        " open a new pull request. See the"
        f" [contributing guide]({base}/blob/master/CONTRIBUTING.md#first-time-contributors)"
        " for details."
    )


def denounced_message(kind: str) -> str:
    return f"This account is on RomM's denounced list, so this {kind} was closed automatically."


def reopened_by_maintainer(gh: GitHub, event: dict[str, Any], author: str) -> bool:
    sender = event["sender"]["login"]
    return event["action"] == "reopened" and sender != author and gh.has_write(sender)


def check(gh: GitHub, event: dict[str, Any], item: dict[str, Any], kind: str) -> None:
    author = item["user"]["login"]
    if reopened_by_maintainer(gh, event, author):
        print(f"{kind} reopened by a maintainer, skipping")
        return
    default_branch = event["repository"]["default_branch"]
    vouch_list, _ = gh.load_list(default_branch)
    association = item.get("author_association", "NONE")
    is_bot = item["user"].get("type") == "Bot"
    has_write = (
        vouch_list.status(author) is None
        and not is_bot
        and association not in TRUSTED_ASSOCIATIONS
        and gh.has_write(author)
    )
    result = verdict(
        vouch_list, author, is_bot=is_bot, association=association, has_write=has_write
    )
    print(f"{author}: {result}")
    if result == "allow" or (kind == "issue" and result == "unvouched"):
        return
    message = (
        denounced_message(kind) if result == "denounced" else unvouched_message(gh.repo)
    )
    gh.comment(item["number"], message)
    gh.close(item["number"])


def find_pending_pr(gh: GitHub) -> dict[str, Any] | None:
    owner = gh.repo.split("/")[0]
    pulls = gh.request(
        "GET", gh.repo_path(f"/pulls?state=open&head={owner}:{PENDING_BRANCH}")
    )
    return pulls[0] if pulls else None


def reset_pending_branch(gh: GitHub, default_branch: str) -> None:
    head = gh.request("GET", gh.repo_path(f"/git/ref/heads/{default_branch}"))
    sha = head["object"]["sha"]
    try:
        gh.request(
            "PATCH",
            gh.repo_path(f"/git/refs/heads/{PENDING_BRANCH}"),
            {"sha": sha, "force": True},
        )
    except urllib.error.HTTPError as error:
        if error.code not in (404, 422):
            raise
        gh.request(
            "POST",
            gh.repo_path("/git/refs"),
            {"ref": f"refs/heads/{PENDING_BRANCH}", "sha": sha},
        )


def manage(gh: GitHub, event: dict[str, Any]) -> None:
    comment = event["comment"]
    issue = event["issue"]
    command = parse_command(comment["body"])
    if command is None:
        return
    actor = comment["user"]["login"]
    if not gh.has_write(actor):
        print(f"{actor} lacks write access, ignoring !{command.keyword}")
        return

    target = command.user or issue["user"]["login"]
    pending = find_pending_pr(gh)
    if pending is None:
        reset_pending_branch(gh, event["repository"]["default_branch"])
    vouch_list, sha = gh.load_list(PENDING_BRANCH)
    change = apply_command(vouch_list, command, target)
    if change is None:
        gh.comment(issue["number"], f"No change: {target} is already in that state.")
        return

    content = base64.b64encode(vouch_list.render().encode()).decode()
    gh.request(
        "PUT",
        gh.repo_path(f"/contents/{LIST_PATH}"),
        {
            "message": f"chore(vouch): {change}",
            "content": content,
            "sha": sha,
            "branch": PENDING_BRANCH,
        },
    )

    changes, closes = (
        parse_pending_pr_body(pending["body"] or "") if pending else ([], [])
    )
    changes.append(f"{change[0].upper()}{change[1:]} (#{issue['number']}, by @{actor})")
    is_request = (
        command.keyword == "vouch"
        and "pull_request" not in issue
        and (issue.get("type") or {}).get("name") == VOUCH_REQUEST_TYPE
    )
    if is_request and issue["number"] not in closes:
        closes.append(issue["number"])
    body = pending_pr_body(changes, closes)

    if pending is None:
        pending = gh.request(
            "POST",
            gh.repo_path("/pulls"),
            {
                "title": "chore(vouch): update the vouch list",
                "head": PENDING_BRANCH,
                "base": event["repository"]["default_branch"],
                "body": body,
            },
        )
    else:
        gh.request("PATCH", gh.repo_path(f"/pulls/{pending['number']}"), {"body": body})

    gh.comment(
        issue["number"],
        f"Queued: {change}. It takes effect once #{pending['number']} is merged.",
    )


def validate(path: str) -> int:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    try:
        vouch_list = VouchList.parse(text)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    keys = [e.key for e in vouch_list.entries if e.is_github]
    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    if duplicates:
        print(f"{path} lists these handles more than once: {', '.join(duplicates)}")
        return 1
    if vouch_list.render() != text:
        print(f"{path} isn't sorted by handle, or has comments after the first entry")
        return 1
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "validate":
        return validate(argv[2])
    if len(argv) != 2 or argv[1] not in ("check-pr", "check-issue", "manage"):
        print(__doc__, file=sys.stderr)
        return 2

    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as handle:
        event = json.load(handle)
    gh = GitHub(os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"])
    if argv[1] == "check-pr":
        check(gh, event, event["pull_request"], "pull request")
    elif argv[1] == "check-issue":
        check(gh, event, event["issue"], "issue")
    else:
        manage(gh, event)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
