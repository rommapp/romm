# Database engines, search and the core models

## Engines

| Database       | Driver                     | Status                   |
| -------------- | -------------------------- | ------------------------ |
| MariaDB 10.11+ | `mariadb+mariadbconnector` | Fallback                 |
| MySQL 8.0.17+  | `mysql+pymysql`            | Supported                |
| PostgreSQL 16+ | `postgresql+psycopg`       | Default, 19+ recommended |

MariaDB 10.5 and 10.6 reached upstream end of life in June 2025 and July 2026, so 10.11 is the oldest LTS still receiving fixes.

On each PR, `pytest.yml` runs the test suite on MariaDB, MySQL 8.4, and the oldest and newest supported PostgreSQL. `migrations.yml` runs the migrations on MariaDB and the same PostgreSQL versions, and also on MariaDB 10.11, which predates the 11.6 `uca1400` collation default. A weekly run of `pytest.yml` covers the PostgreSQL versions in between.

Migrations are written for MariaDB, including its `IF [NOT] EXISTS` guards on indexes and columns. MySQL Server rejects that syntax, so `utils/alembic_mysql.py` replaces Alembic's MySQL implementation with one that checks the catalog instead.

Query SQL that differs between engines lives in `utils/sql_dialect.py` (`DialectCase` and the helpers built on it), which picks each engine's spelling when the statement compiles. Handlers don't branch on `ROMM_DB_DRIVER`.

### The PostgreSQL minimum

Queries and migrations must work on PostgreSQL 16 and must not branch on the server version. Startup checks and warnings may read the version.

The minimum, newest tested and default versions are the `*_POSTGRESQL_MAJOR` constants in `utils/database_versions.py`. `tests/test_postgresql_versions.py` fails when CI, the compose files or the setup docs name other versions. To print the database requirements table for the docs, run `uv run python -m tools.generate_database_requirements` from `backend/`.

The minimum can be raised for a feature that is worth it. If a newer feature would do the job clearly better, don't work around it silently:

1. If version 16 can do the job reasonably well, write the query or migration for it. Name the newer feature and its benefit in the PR description, and tell the user.
2. If version 16 can't do it well, stop and tell the user. Make the case in an issue that covers the feature, its measured benefit over the best version 16 approach, and which users would have to upgrade.
3. If the team agrees, the new minimum is announced at least one release ahead, with an upgrade guide.
4. The minimum is raised in its own PR (`MIN_POSTGRESQL_MAJOR`, CI, docs and any startup check), and the feature follows in a later one.

## Gallery search

The gallery search never scans `roms`, whose rows carry every provider's metadata blob. It matches against `roms_search`, a narrow copy of each ROM's folded name, aliases and filename. Triggers on `roms` keep it in sync, as they do `roms_facets` for the filter values. The search index is on `roms_search`: FULLTEXT on MariaDB and MySQL, pg_trgm on PostgreSQL. `utils/fulltext.py` reads InnoDB's full-text token sizes and stopwords from the server and splits search words the way its parser does, so a search can require the words the FULLTEXT index holds and check the rest with `LIKE`.

Titles and search words are folded in Python by `utils/title_folding.py` (accents, case, width, kana, ß and the like, with punctuation turned into spaces) before they are stored or compared, so MariaDB and MySQL compare the titles byte for byte. Each stored title opens with a space, so on every engine a search word matches where a word starts with one `LIKE '% word%'`, as FULLTEXT matches. Words in scripts written without spaces, such as Japanese, match anywhere. On MariaDB and MySQL, the join from the matches back to `roms` reads a narrow covering index instead of each match's wide row.

## Core relationships

- A **platform** owns its **roms** and its **firmware**.
- A **rom** owns its files, aggregated metadata and notes, and relates to sibling roms.
- A **user** owns saves, states and screenshots (each tied to a rom), per-rom user data, collections, devices, client tokens and play sessions.
- A **channel** is one playthrough of one ROM file, keyed by the file's SHA-1, or by its name and size when it has no hash. A physical game has no file, so its channels are keyed by its `fs_name` and a size of -1, which no file has, and routes identify it by `rom_id` instead of `rom_file_id`. A channel points at its current **snapshot**, a fixed save plus a bank of states (`snapshot_states`); earlier snapshots form its history and stale pushes become branches. Devices record the snapshot they hold per channel (`device_channel_sync`), and pinning a snapshot keeps it from being pruned.
- **Collections** come in three kinds: hand-picked (`collections_roms`), smart (saved filters) and virtual (a view over metadata).
- **Permission groups** hold entity and action grants, hidden entities and age settings. A user adds their own grant overrides and hidden entities, and their age settings replace the group's when set.
