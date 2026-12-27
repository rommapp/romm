"""Copy a PostgreSQL library into a new SQLite one, stopping at the baseline revision.

Running `alembic upgrade head` afterwards then upgrades a full library.
"""

import json
import os
import subprocess  # nosec B404 - fixed commands, no shell
import sys

from tools.sqlite_poc import common

os.environ.update(common.environment("sqlite"))
os.chdir(common.BACKEND)
sys.path.insert(0, str(common.BACKEND))

import sqlalchemy as sa  # noqa: E402

from handler.database.base_handler import sync_engine  # noqa: E402
from models import load_all_models  # noqa: E402
from models.base import BaseModel  # noqa: E402
from utils.alembic_sqlite import BASELINE_REVISION  # noqa: E402

FILLED_BY_TRIGGERS = {
    "virtual_collection_roms",
    "rom_identity_keys",
    "roms_facets",
    "roms_search",
}
CHUNK = 500


def main() -> None:
    if common.SQLITE_PATH.exists():
        raise SystemExit(f"{common.SQLITE_PATH} already exists")
    subprocess.run(  # nosec B603 B607
        [sys.executable, "-m", "alembic", "upgrade", BASELINE_REVISION], check=True
    )
    load_all_models()
    source = sa.create_engine(
        sa.URL.create(
            "postgresql+psycopg",
            common.POSTGRES["DB_USER"],
            common.POSTGRES["DB_PASSWD"],
            common.POSTGRES["DB_HOST"],
            int(common.POSTGRES["DB_PORT"]),
            common.POSTGRES["DB_NAME"],
        )
    )
    present = sa.inspect(sync_engine)
    tables = [
        table
        for table in BaseModel.metadata.sorted_tables
        if table.name in present.get_table_names()
        and table.name not in FILLED_BY_TRIGGERS
    ]
    counts = {}
    with source.connect() as reader, sync_engine.connect() as writer:
        writer.exec_driver_sql("PRAGMA foreign_keys = OFF")
        writer.commit()
        with writer.begin():
            for table in reversed(tables):
                writer.execute(table.delete())
            for table in tables:
                writable = {
                    column["name"]
                    for column in present.get_columns(table.name)
                    if not column.get("computed")
                }
                columns = [
                    sa.column(column.name, column.type)
                    for column in table.columns
                    if column.name in writable
                ]
                target = sa.table(table.name, *columns)
                rows = reader.execution_options(yield_per=CHUNK).execute(
                    sa.select(*target.c)
                )
                counts[table.name] = 0
                for chunk in rows.mappings().partitions(CHUNK):
                    writer.execute(target.insert(), [dict(row) for row in chunk])
                    counts[table.name] += len(chunk)
        writer.exec_driver_sql("PRAGMA optimize = 0x10002")
    print(json.dumps({name: count for name, count in counts.items() if count}))


if __name__ == "__main__":
    main()
