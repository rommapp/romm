"""Assert CI, the compose files and the setup docs match the supported PostgreSQL versions."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from utils.database_versions import (
    DEFAULT_POSTGRESQL_MAJOR,
    MIN_POSTGRESQL_MAJOR,
    NEWEST_TESTED_POSTGRESQL_MAJOR,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
EXAMPLE_COMPOSE = "examples/docker-compose.example.yml"

# The dev container only mounts backend/, so the workflows are missing there.
pytestmark = pytest.mark.skipif(
    not WORKFLOWS.exists(), reason="the workflows are not in this checkout"
)

# Tags filled in from a workflow's matrix don't match. The matrix tests check those.
# The second branch finds images with no tag, which mean `latest`.
IMAGE_PATTERN = re.compile(
    r"""\bpostgres:(\w+)|\bimage:[ ]*["']?(?:[\w.]+/)*postgres["']?[ ]*(?:[@#]|$)""",
    re.MULTILINE,
)

# docker-compose.oidc.yml is left out because its PostgreSQL belongs to Authentik.
DEV_COMPOSE_FILES = ("docker-compose.yml", "backend/docker-compose.test.yml")


def _image_majors(path: Path) -> set[str]:
    """The first part of each image tag in `path`, such as `19` or `trixie`."""
    return {tag or "latest" for tag in IMAGE_PATTERN.findall(path.read_text())}


def _matrix(workflow: str, job: str) -> dict[str, Any]:
    config = yaml.safe_load((WORKFLOWS / workflow).read_text())
    matrix: dict[str, Any] = config["jobs"][job]["strategy"]["matrix"]
    return matrix


@pytest.mark.parametrize(
    "image, expected",
    [
        ("postgres:19", {"19"}),
        ("postgres:19.0-alpine3.25", {"19"}),
        ("postgres:19-trixie@sha256:0123", {"19"}),
        ("docker.io/library/postgres:18-bookworm", {"18"}),
        ("postgres:trixie", {"trixie"}),
        ("postgres:latest", {"latest"}),
        ("postgres", {"latest"}),
        ('"postgres" # comment', {"latest"}),
        ("postgres@sha256:0123", {"latest"}),
        ("postgres:${{ matrix.postgres }}", set()),
        ("postgres-exporter", set()),
    ],
)
def test_image_majors_reads_every_tag_style(
    tmp_path: Path, image: str, expected: set[str]
) -> None:
    compose = tmp_path / "compose.yml"
    compose.write_text(f"services:\n  db:\n    image: {image}\n    ports: []\n")
    assert _image_majors(compose) == expected


def test_the_versions_are_in_order() -> None:
    assert (
        MIN_POSTGRESQL_MAJOR
        <= DEFAULT_POSTGRESQL_MAJOR
        <= NEWEST_TESTED_POSTGRESQL_MAJOR
    )


@pytest.mark.parametrize(
    "workflow, job",
    [("pytest.yml", "pytest"), ("migrations.yml", "migrate-postgres")],
)
def test_pull_requests_run_on_the_oldest_and_newest_versions(
    workflow: str, job: str
) -> None:
    legs = _matrix(workflow, job)["include"]
    majors = {int(leg["postgres"]) for leg in legs if "postgres" in leg}
    assert majors == {MIN_POSTGRESQL_MAJOR, NEWEST_TESTED_POSTGRESQL_MAJOR}


def test_the_weekly_run_covers_the_versions_in_between() -> None:
    matrix = _matrix("pytest.yml", "pytest-postgres-intermediate")
    assert {int(major) for major in matrix["postgres"]} == set(
        range(MIN_POSTGRESQL_MAJOR + 1, NEWEST_TESTED_POSTGRESQL_MAJOR)
    )


def test_ci_and_dev_images_use_the_newest_tested_version() -> None:
    paths = [*WORKFLOWS.glob("*.yml"), *(REPO_ROOT / p for p in DEV_COMPOSE_FILES)]
    majors = {
        str(path.relative_to(REPO_ROOT)): found
        for path in paths
        if (found := _image_majors(path))
    }
    # Guards the check below against a pattern that matches nothing.
    assert {*DEV_COMPOSE_FILES, ".github/workflows/e2e.yml"} <= majors.keys()

    outdated = {
        path: found
        for path, found in majors.items()
        if found != {str(NEWEST_TESTED_POSTGRESQL_MAJOR)}
    }
    assert not outdated, (
        f"expected postgres:{NEWEST_TESTED_POSTGRESQL_MAJOR} "
        f"(NEWEST_TESTED_POSTGRESQL_MAJOR in utils/database_versions.py), found {outdated}"
    )


def test_the_example_compose_file_uses_the_default_version() -> None:
    assert _image_majors(REPO_ROOT / EXAMPLE_COMPOSE) == {str(DEFAULT_POSTGRESQL_MAJOR)}


@pytest.mark.parametrize(
    "path", ["env.template", EXAMPLE_COMPOSE, "DEVELOPER_SETUP.md"]
)
def test_the_setup_docs_state_the_minimum_version(path: str) -> None:
    stated = re.findall(r"PostgreSQL (\d+) or newer", (REPO_ROOT / path).read_text())
    assert stated == [str(MIN_POSTGRESQL_MAJOR)]
