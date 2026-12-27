# RomM on SQLite: proof of concept

A first working version, meant for review. It isn't proposed for release.

**SQLite runs RomM, passes RomM's backend tests and takes the same migrations as the other databases.** It needs no database server, uses the least memory and is quick for a household. Postgres is still better for very large libraries, heavy use and network storage, and slimmed down it uses only 38 MB more.

- [SQLite as a database for RomM](sqlite-vs-postgres.html): strengths and weaknesses, with charts
- [RomM on low-memory machines](low-memory.html), with settings for every database

Download the pages to open them: GitHub shows their source.

## Try it

Start with an empty database. Moving an existing library over isn't built.

```bash
ROMM_DB_DRIVER=sqlite
DB_SQLITE_PATH=/romm/database/romm.db # optional, this is the default for DB_NAME=romm
```

- Mount the database folder as a volume on a **local disk**. SQLite's WAL mode doesn't work over NFS or SMB.
- Don't back up by copying the `.db` file while RomM runs: recent writes are in the `-wal` file beside it. Use `sqlite3 romm.db ".backup copy.db"`.
- Not tried yet: RomM's Docker image. Everything here ran directly on Linux with SQLite 3.53.1.

## How it works

| Part                                | Where                                                                      |
| ----------------------------------- | -------------------------------------------------------------------------- |
| Connections, locking, timeouts      | [`utils/sqlite_dialect.py`](../../backend/utils/sqlite_dialect.py)         |
| Alembic operations                  | [`utils/alembic_sqlite.py`](../../backend/utils/alembic_sqlite.py)         |
| The one safe way to rebuild a table | [`utils/sqlite_rebuild.py`](../../backend/utils/sqlite_rebuild.py)         |
| Starting schema                     | [`alembic/sqlite_baseline.sql`](../../backend/alembic/sqlite_baseline.sql) |
| Generated columns, triggers, views  | [`utils/roms_columns.py`](../../backend/utils/roms_columns.py)             |

### Migrations

There are no parallel migrations. A new SQLite database starts from one frozen schema at revision `0174_save_appdata_hash`, then runs `0175` onwards from the same files as every other database.

A revision needs SQLite-specific lines only where it contains hand-written SQL. Of the four since the baseline, two did.

**The main risk is rebuilding `roms`.** SQLite can't alter most of a table in place, so the table is copied and the old one dropped. With foreign keys on, that drop also deletes every row that points to a ROM, in 11 tables, without an error. So:

- every rebuild goes through one function, which refuses to run while foreign keys are on
- all pending revisions share one transaction
- broken references are checked before it commits, and any failure rolls everything back

On a copy of a real-size library (20,153 ROMs, 421,212 rows), upgrading from `0174` to `0178` took 6.2 s, against 17.3 s on Postgres. Every row was kept, and the integrity and reference checks passed.

## Tests

The same backend tests on each database, run locally:

| Database    | Passed | Failed | Skipped |
| ----------- | -----: | -----: | ------: |
| SQLite      | 12,880 |      0 |     164 |
| Postgres 18 | 12,997 |      0 |      47 |
| MariaDB 13  | 13,002 |      0 |      42 |

SQLite skips more because its databases start at `0174`, so tests of older revisions don't apply. CI doesn't run SQLite yet, and MySQL wasn't run locally.

## Results

20,153 ROMs, stock settings, two API workers, 10 people browsing during a scan. Middle of 2 rounds. No request failed.

| Measure                                               | SQLite | Postgres | MariaDB |
| ----------------------------------------------------- | -----: | -------: | ------: |
| Peak memory: API, scan process and database (MB)      |    627 |      815 |     925 |
| Scan writes (ROMs/s)                                  |   51.5 |     33.5 |    29.4 |
| Gallery read, one at a time, median of 64 views (ms)  |     91 |      104 |     163 |
| The same at 100,108 ROMs, 65 views (ms)               |    293 |      223 | not run |
| Search, one request per person every 2 s, median (ms) |    114 |      114 |     213 |
| Search, no pauses, median (ms)                        |    813 |      369 |     420 |

One API worker on two CPU cores, with Postgres slimmed down:

| Measure              | SQLite | Postgres, slim |
| -------------------- | -----: | -------------: |
| Memory at rest (MB)  |    202 |            232 |
| Peak memory (MB)     |    400 |            438 |
| Scan writes (ROMs/s) |   49.1 |           30.3 |

SQLite and Postgres returned the same games for every gallery view, at both sizes. Games with nearly the same rating can swap places, because SQLite rounds ratings to two decimals, as MariaDB does. In `results/gallery.json`, one genre view and the "last updated" order also differ. Earlier scan tests had edited different games on each database, so that isn't a query difference.

## Known gaps

| Gap                                         | What a user would see                                                        |
| ------------------------------------------- | ---------------------------------------------------------------------------- |
| Accents aren't sorted by language           | "Éclair" comes after "Zork", under its own letter                            |
| Letter case only matches for ASCII          | "É" and "é" are different                                                    |
| Usernames differ by case                    | "Emily" and "emily" can both sign up                                         |
| Column length limits aren't enforced        | an overlong file name is stored, not refused                                 |
| Table rebuilds leave free space in the file | the 100,108-ROM file is 2 GB until it's compacted with `VACUUM`              |
| No way to move an existing library          | new installs only                                                            |
| Some constraints have no name               | a revision that drops one stops with a clear error and needs a SQLite branch |

## What a review should look at first

1. `rebuild_table`: can any path lose rows, indexes or triggers?
2. The starting schema: is one frozen file at `0174` acceptable to maintain?
3. Whether a no-server install is worth a fourth database engine in every future revision with hand-written SQL.

## Repeat the measurements

The tools are in [`backend/tools/sqlite_poc`](../../backend/tools/sqlite_poc). They need `oha`, a Valkey container, and Postgres and MariaDB containers holding the same library at the latest revision. Set the `POC_*` variables read in `common.py`, and put `POC_LIBRARY` on a real disk, not `/tmp`.

```bash
cd backend
python -m tools.sqlite_poc.load_library          # copy the library into SQLite at 0174
ROMM_DB_DRIVER=sqlite DB_SQLITE_PATH="$POC_LIBRARY/romm.db" alembic upgrade head
python -m tools.sqlite_poc.gallery compare 2
python -m tools.sqlite_poc.ten_users 15 2
python -m tools.sqlite_poc.ten_users 10 2 --non-stop
python -m tools.sqlite_poc.ten_users 10 2 --low-memory
```

Raw results are in [`results`](results). The `page-*` files hold the data behind the low-memory page, which was measured with an early build.

AI use: Claude Code wrote the code, tests, measurements and this report, directed by a RomM maintainer.
