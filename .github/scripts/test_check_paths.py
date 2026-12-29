"""Run with `python3 -B -m unittest discover -s .github/scripts -p "test_check_paths.py"`."""

from __future__ import annotations

import unittest

from check_paths import Tree, missing_paths

TREE = Tree(
    {
        "backend/utils/m3u.py",
        "docker/nginx/js/decode.js",
        "frontend/scripts/aliases.ts",
        "frontend/src/app/_rom/_jsdos/jsDosRuntime.ts",
        "frontend/src/lib/ui/forms/RSelect/index.ts",
    }
)


def missing(text: str, doc: str = "AGENTS.md") -> list[str]:
    return [item.path for item in missing_paths(doc, text, TREE)]


class MissingPathsTest(unittest.TestCase):
    def test_accepts_tracked_files_and_folders(self) -> None:
        text = "`backend/utils/m3u.py`, `docker/nginx/` and frontend/src/app/_rom."
        self.assertEqual(missing(text), [])

    def test_reports_a_moved_file_with_its_line(self) -> None:
        [item] = missing_paths("AGENTS.md", "Read\n`backend/utils/gone.py`.", TREE)
        self.assertEqual((item.line, item.path), (2, "backend/utils/gone.py"))

    def test_reads_paths_inside_config_regexes(self) -> None:
        old = r'"/^frontend/src/views/Player/jsDosRuntime\\.ts$/"'
        new = r'"/^frontend/src/app/_rom/_jsdos/jsDosRuntime\\.ts$/"'
        self.assertEqual(
            missing(old, "renovate.json"),
            ["frontend/src/views/Player/jsDosRuntime.ts"],
        )
        self.assertEqual(missing(new, "renovate.json"), [])

    def test_resolves_short_paths_in_frontend_docs(self) -> None:
        text = "`lib/ui/forms/RSelect`, `src/app/_rom/` and `lib/forms/RSelect`"
        self.assertEqual(missing(text, "frontend/AGENTS.md"), ["lib/forms/RSelect"])
        self.assertEqual(missing("`lib/forms/RSelect`"), [])

    def test_accepts_paths_relative_to_a_stack(self) -> None:
        text = "run: tsx scripts/aliases.ts"
        self.assertEqual(missing(text, ".github/workflows/x.yml"), [])

    def test_a_glob_has_to_match_something(self) -> None:
        text = "`docker/nginx/js/**` `frontend/**/*.ts` `docker/apache/**`"
        self.assertEqual(missing(text), ["docker/apache/**"])

    def test_skips_what_is_not_a_repo_path(self) -> None:
        text = (
            "docker/login-action@8aa5831 https://example.com/docker/x "
            "frontend/src/<name>/x.ts docker/${NAME}/run /usr/scripts/run"
        )
        self.assertEqual(missing(text), [])


if __name__ == "__main__":
    unittest.main()
