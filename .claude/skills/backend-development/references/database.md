# Database engines, search and the core models

## Engines

| Database       | Driver                     | Status    |
| -------------- | -------------------------- | --------- |
| MariaDB 10.11+ | `mariadb+mariadbconnector` | Default   |
| MySQL 8.0.17+  | `mysql+pymysql`            | Supported |
| PostgreSQL     | `postgresql+psycopg`       | Supported |

MariaDB 10.5 and 10.6 reached upstream end of life in June 2025 and July 2026, so
10.11 is the oldest LTS still receiving fixes.

CI runs the test suite against MariaDB, MySQL 8.4 and PostgreSQL, and the migration
suite additionally against MariaDB 10.11, which predates the 11.6 `uca1400` collation
default.

Migrations are written for MariaDB, including its `IF [NOT] EXISTS` guards on
indexes and columns. MySQL Server rejects that syntax, so `utils/alembic_mysql.py`
replaces Alembic's MySQL implementation with one that checks the catalog instead.

Query SQL that differs between engines lives in `utils/sql_dialect.py`
(`DialectCase` and the helpers built on it), which picks each engine's spelling
when the statement compiles. Handlers don't branch on `ROMM_DB_DRIVER`.

## Gallery search

The gallery search never scans `roms`, whose rows carry every provider's
metadata blob. It matches against `roms_search`, a narrow copy of each ROM's
folded name, aliases and filename that triggers on `roms` keep in sync, as
`roms_facets` does for the filter values. The search index lives there: FULLTEXT
on MariaDB and MySQL, pg_trgm on PostgreSQL. `utils/fulltext.py` reads InnoDB's
full-text token sizes and stopwords from the server and splits search words the
way its parser does, so a search can require the words the FULLTEXT index holds
and check the rest with `LIKE`.

Titles and search words are folded in Python by `utils/title_folding.py`
(accents, case, width, kana, ß and the like, with punctuation turned into
spaces) before they are stored or compared, so MariaDB and MySQL compare the
titles byte for byte. Each stored title opens with a space, so on every engine
a search word matches where a word starts with one `LIKE '% word%'`, as FULLTEXT
matches. Words in scripts written without spaces, such as Japanese, match
anywhere. On those two, the join from the matches back to
`roms` reads a narrow covering index instead of each match's wide row.

## Core relationships

- A **platform** owns its **roms** and its **firmware**.
- A **rom** owns its files, aggregated metadata and notes, and relates to sibling roms.
- A **user** owns saves, states and screenshots (each tied to a rom), per-rom user data, collections, devices, client tokens and play sessions.
- A **channel** is one playthrough of one ROM file, keyed by its SHA-1 (or name and size when unhashed). A physical game has no file, so its channels key to its `fs_name` at size -1, which no file has, and routes name it by `rom_id` instead of `rom_file_id`. It points at its current **snapshot**, a fixed save plus a bank of states (`snapshot_states`); earlier snapshots form its history and stale pushes become branches. Devices record the snapshot they hold per channel (`device_channel_sync`), and pins keep a snapshot from pruning.
- **Collections** come in three kinds: hand-picked (`collections_roms`), smart (saved filters) and virtual (a view over metadata).
- **Permission groups** hold entity and action grants, hidden entities and age settings. A user adds their own grant overrides and hidden entities, and their age settings replace the group's when set.
