from __future__ import annotations

import os
import unittest
import urllib.error
from email.message import Message
from typing import Any
from unittest import mock

import assign_reviewers
from assign_reviewers import ChangedFile, Footprint, choose, footprints, reviewer_for
from vouch import GitHub, VouchList


def resolution(owners: list[str], status: str = "active") -> dict[str, Any]:
    return {"owners": owners, "status": status}


class FakeGitHub(GitHub):
    def __init__(self, files: list[dict[str, Any]], refuse: set[str]) -> None:
        super().__init__("token", "rommapp/romm")
        self.files = files
        self.refuse = refuse
        self.requested: list[str] = []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        if method == "GET":
            page = int(path.rsplit("page=", 1)[1])
            size = assign_reviewers.PER_PAGE
            return self.files[(page - 1) * size : page * size]
        login = body["reviewers"][0]
        if login in self.refuse:
            raise urllib.error.HTTPError(path, 422, "error", Message(), None)
        self.requested.append(login)
        return None


class ReviewerForTest(unittest.TestCase):
    def test_takes_the_first_owner(self) -> None:
        self.assertEqual(reviewer_for(["@zurdi15", "@gantoine"], "alice"), "zurdi15")

    def test_skips_the_author_whatever_the_case(self) -> None:
        self.assertEqual(reviewer_for(["@Zurdi15", "@gantoine"], "zurdi15"), "gantoine")

    def test_ignores_team_slugs(self) -> None:
        self.assertIsNone(reviewer_for(["core-developers"], "alice"))

    def test_none_when_the_author_is_the_only_owner(self) -> None:
        self.assertIsNone(reviewer_for(["@gantoine"], "gantoine"))

    def test_skips_refused_owners(self) -> None:
        self.assertEqual(
            reviewer_for(["@Ghost", "@gantoine"], "alice", ["ghost"]), "gantoine"
        )


class FootprintsTest(unittest.TestCase):
    def test_sums_lines_and_files_per_reviewer(self) -> None:
        files = [
            ChangedFile("a.py", 4),
            ChangedFile("b.py", 6),
            ChangedFile("c.vue", 1),
        ]
        resolutions = {
            "a.py": resolution(["@sdornan"]),
            "b.py": resolution(["@sdornan"]),
            "c.vue": resolution(["@zurdi15"]),
        }
        found = footprints(files, resolutions, "alice")
        self.assertEqual(
            [(f.login, f.lines, f.files) for f in found],
            [("sdornan", 10, 2), ("zurdi15", 1, 1)],
        )

    def test_skips_generated_files_but_not_ownership_files(self) -> None:
        files = [ChangedFile("uv.lock", 900), ChangedFile("gen/owners.yaml", 2)]
        resolutions = {
            "uv.lock": resolution(["@gantoine"], "generated"),
            "gen/owners.yaml": resolution(["@gantoine"], "generated"),
        }
        found = footprints(files, resolutions, "alice")
        self.assertEqual([(f.login, f.lines) for f in found], [("gantoine", 2)])

    def test_skips_unowned_paths(self) -> None:
        files = [ChangedFile("a.py", 50)]
        self.assertEqual(footprints(files, {"a.py": resolution([])}, "alice"), [])


class ChooseTest(unittest.TestCase):
    def test_requests_substantive_owners_only(self) -> None:
        big = Footprint("sdornan", 1, 40)
        small = Footprint("zurdi15", 1, 2)
        self.assertEqual(choose([big, small]), ([big], [small]))

    def test_three_small_files_are_substantive(self) -> None:
        many = Footprint("zurdi15", 3, 3)
        self.assertEqual(choose([many]), ([many], []))

    def test_requests_the_largest_when_none_is_substantive(self) -> None:
        first = Footprint("sdornan", 1, 5)
        second = Footprint("zurdi15", 1, 2)
        self.assertEqual(choose([first, second]), ([first], [second]))

    def test_caps_the_requested_reviewers(self) -> None:
        found = [Footprint(name, 1, 50) for name in ("a", "b", "c")]
        requested, skipped = choose(found)
        self.assertEqual(len(requested), assign_reviewers.MAX_REVIEWERS)
        self.assertEqual(skipped, found[assign_reviewers.MAX_REVIEWERS :])


class GitHubCallsTest(unittest.TestCase):
    def test_pages_through_changed_files(self) -> None:
        files = [{"filename": f"f{n}.py", "changes": 1} for n in range(150)]
        found = assign_reviewers.changed_files(FakeGitHub(files, set()), 1)
        self.assertEqual(len(found), 150)

    def test_keeps_requesting_after_a_refusal(self) -> None:
        gh = FakeGitHub([], {"ghost"})
        refused = assign_reviewers.request_reviews(gh, 1, ["ghost", "sdornan"])
        self.assertEqual(refused, ["ghost"])
        self.assertEqual(gh.requested, ["sdornan"])

    def test_refused_owner_hands_files_to_the_next_owner(self) -> None:
        gh = FakeGitHub([{"filename": "a.py", "changes": 40}], {"ghost"})
        resolutions = {"a.py": resolution(["@ghost", "@gantoine"])}
        with (
            mock.patch.object(assign_reviewers, "resolve", return_value=resolutions),
            mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}),
        ):
            assign_reviewers.assign(gh, {"number": 1, "user": {"login": "alice"}})
        self.assertEqual(gh.requested, ["gantoine"])


class AuthorAllowedTest(unittest.TestCase):
    def event(self, login: str) -> dict[str, Any]:
        return {
            "repository": {"default_branch": "master"},
            "pull_request": {
                "user": {"login": login, "type": "User"},
                "author_association": "CONTRIBUTOR",
            },
        }

    def check(self, login: str) -> bool:
        gh = GitHub("token", "rommapp/romm")
        vouch_list = VouchList.parse("vouched\n-denounced\n")
        with (
            mock.patch.object(gh, "load_list", return_value=(vouch_list, "sha")),
            mock.patch.object(gh, "has_write", return_value=False),
        ):
            return assign_reviewers.author_allowed(gh, self.event(login))

    def test_allows_vouched_authors(self) -> None:
        self.assertTrue(self.check("vouched"))

    def test_rejects_unvouched_and_denounced_authors(self) -> None:
        self.assertFalse(self.check("stranger"))
        self.assertFalse(self.check("denounced"))


class RepositoryOwnersTest(unittest.TestCase):
    """Resolve real paths through the pinned owners-yaml against this checkout."""

    def test_routes_areas_to_their_owners(self) -> None:
        expected = {
            "backend/handler/metadata/igdb_handler.py": ["@sdornan", "@gantoine"],
            "frontend/src/lib/forms/RInput.vue": ["@zurdi15", "@gantoine"],
            "backend/endpoints/roms/__init__.py": ["@gantoine", "@sdornan"],
            "backend/islands/streaming/tasks.py": ["@LoneAngelFayt", "@gantoine"],
            "frontend/src/islands/streaming/store.ts": ["@LoneAngelFayt", "@gantoine"],
            "docker-compose.streaming.yml": ["@LoneAngelFayt", "@gantoine"],
            "backend/islands/snapshots/db.py": ["@tmgast", "@gantoine"],
            "backend/models/snapshot.py": ["@tmgast", "@gantoine"],
            "frontend/src/islands/netplay/api.ts": ["@gantoine", "@sdornan"],
        }
        resolutions = assign_reviewers.resolve([*expected, "uv.lock"])
        self.assertEqual(resolutions.pop("uv.lock")["status"], "generated")
        self.assertEqual({p: r["owners"] for p, r in resolutions.items()}, expected)


if __name__ == "__main__":
    unittest.main()
