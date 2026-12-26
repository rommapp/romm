"""Pulling old RomM images and running their real migrations."""

import hashlib
import subprocess  # nosec B404
import threading
from pathlib import Path

from tools.upgrade_matrix.proc import CommandFailed, run
from tools.upgrade_matrix.releases import IMAGE_REPOSITORIES, VERSIONS_DIR, git
from tools.upgrade_matrix.servers import PREFIX, Server

# A release that waits on its own lock never returns.
MIGRATION_TIMEOUT = 300
_pull_lock = threading.Lock()


class ReleaseImage:
    """The published image of one release, pulled on entry and removed on exit."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.reference = ""
        self._pulled = False

    def __enter__(self) -> "ReleaseImage":
        errors = []
        for repository in IMAGE_REPOSITORIES:
            reference = f"{repository}:{self.tag}"
            try:
                run(["docker", "image", "inspect", reference])
                self.reference = reference
                return self
            except CommandFailed:
                pass
            try:
                with _pull_lock:
                    run(["docker", "pull", "-q", reference])
                self.reference, self._pulled = reference, True
                return self
            except CommandFailed as exc:
                errors.append(str(exc)[-300:])
        raise CommandFailed(f"No image for {self.tag}: {errors}")

    def __exit__(self, *_: object) -> None:
        if self._pulled:
            run(["docker", "rmi", "-f", self.reference])

    def differing_migrations(self) -> list[str]:
        """Migration files whose content in the image is not what the git tag holds."""
        listing = run(
            [
                *("docker", "run", "--rm", "--name", f"{PREFIX}verify-{self.tag}"),
                *("--entrypoint", "sh", self.reference, "-c"),
                "cd /backend/alembic/versions && sha1sum *.py",
            ]
        )
        in_image = {
            name: digest
            for digest, name in (line.split() for line in listing.splitlines())
        }
        in_git = {
            Path(name)
            .name: hashlib.sha1(  # nosec B324
                git("show", f"{self.tag}:{VERSIONS_DIR}/{name}").encode()
            )
            .hexdigest()
            for name in git(
                "ls-tree", "--name-only", f"{self.tag}:{VERSIONS_DIR}"
            ).split()
            if name.endswith(".py")
        }
        return sorted(
            name
            for name in in_image.keys() | in_git.keys()
            if in_image.get(name) != in_git.get(name)
        )

    def migrate(self, server: Server, database: str, romm_dir: Path) -> str:
        """Run what the container runs at start: `alembic upgrade head` in /backend."""
        env = [
            part
            for key, value in server.app_env(database).items()
            for part in ("-e", f"{key}={value}")
        ]
        # The images declare volumes under /romm, which would hide a mount of /romm itself.
        mounts = []
        for folder in ("assets", "resources", "config"):
            (romm_dir / folder).mkdir(parents=True, exist_ok=True)
            mounts += ["-v", f"{romm_dir / folder}:/romm/{folder}"]
        name = f"{PREFIX}migrate-{database}"
        command = [
            *("docker", "run", "--rm", "--network", "host", *mounts),
            *("--name", name, *env),
            *("--entrypoint", "sh", self.reference),
            "-c",
            'export PATH="/src/.venv/bin:/backend/bin:$PATH"; cd /backend && alembic upgrade head',
        ]
        try:
            return run(command, timeout=MIGRATION_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            run(["docker", "rm", "-f", name])
            raise CommandFailed(
                f"TimeoutError: {self.tag} hung and was killed"
            ) from exc
