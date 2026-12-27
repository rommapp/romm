"""`python3 -m upgrade`: upgrade at start, and work with the backups by hand."""

import argparse
import sys
from pathlib import Path

import sqlalchemy as sa
from __version__ import __version__

from config import (
    ROMM_BACKUP_PATH,
    ROMM_BASE_PATH,
    ROMM_UPGRADE_KEEP_BACKUPS,
    ROMM_UPGRADE_RETRY,
    ROMM_UPGRADE_WITHOUT_BACKUP,
)
from config.config_manager import ROMM_USER_CONFIG_FILE
from logger.logger import log, unify_logger
from upgrade.archive import BackupError
from upgrade.engine import Engine
from upgrade.runner import Runner, Settings, UpgradeError
from upgrade.store import Store, choose_root
from upgrade.tables import own_tables
from utils.database import get_db_url


def build_engine() -> Engine:
    engine = sa.create_engine(get_db_url(), poolclass=sa.NullPool)
    if engine.dialect.name == "postgresql":
        from upgrade.postgres import PostgresEngine

        return PostgresEngine(engine, own_tables())
    from upgrade.mysql import MySQLEngine

    return MySQLEngine(engine, own_tables())


def build_runner() -> Runner:
    store = Store(choose_root(Path(ROMM_BASE_PATH), ROMM_BACKUP_PATH))
    settings = Settings(
        config_file=Path(ROMM_USER_CONFIG_FILE),
        version=__version__,
        keep_backups=ROMM_UPGRADE_KEEP_BACKUPS,
        without_backup=ROMM_UPGRADE_WITHOUT_BACKUP,
        retry=ROMM_UPGRADE_RETRY,
    )
    return Runner(build_engine(), store, settings)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python3 -m upgrade", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="upgrade the database (the default)")
    commands.add_parser("list", help="list the backups")
    commands.add_parser("backup", help="take a backup now")
    commands.add_parser("verify", help="check every backup file").add_argument(
        "backup", nargs="?"
    )
    restore = commands.add_parser("restore", help="put a backup back")
    restore.add_argument("backup")
    args = parser.parse_args()

    unify_logger("alembic")
    try:
        return _run(args)
    except (UpgradeError, BackupError) as exc:
        log.critical(str(exc))
        return 1
    except Exception as exc:
        # The backup's own cursors raise the driver's errors as they are.
        driver_error = build_engine().engine.dialect.loaded_dbapi.Error
        if not isinstance(exc, (sa.exc.DBAPIError, driver_error, OSError)):
            raise
        log.critical(
            f"The database or a disk refused a step, or stopped answering: {exc}. "
            "Nothing is lost. The next start puts right what was under way."
        )
        return 1


def _run(args: argparse.Namespace) -> int:
    runner = build_runner()
    match args.command:
        case "list":
            for backup in runner.store.backups():
                revision = ", ".join(backup.revisions) or "empty"
                size = backup.size_bytes // 1024
                print(
                    f"{backup.id}  RomM {backup.version or '?'}  {revision}  {size} KB"
                )
        case "backup":
            print(runner.backup_now().id)
        case "verify":
            for backup in runner.store.backups():
                if args.backup in (None, backup.id):
                    backup.check()
                    print(f"{backup.id}  intact")
        case "restore":
            backup = runner.restore(args.backup)
            log.info(
                f"Now set the image to rommapp/romm:{backup.version or '<that version>'} "
                "before starting RomM again, or this version will upgrade it once more"
            )
        case _:
            runner.upgrade()
    return 0


if __name__ == "__main__":
    sys.exit(main())
