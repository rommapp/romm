# Upgrade matrix

Answers one question: from each old stable release, on each database engine it
supported, does upgrading to a given checkout pass with all data intact?

It needs Docker, the git tags, and `uv`. Everything it generates is invented and
lives in the folders you name. Run it from `backend/`.

```bash
F=/path/to/fixtures
uv run python -m tools.upgrade_matrix build --fixtures $F --roms 300
uv run python -m tools.upgrade_matrix run --fixtures $F --checkout /path/to/romm --out results.json
uv run python -m tools.upgrade_matrix table results.json
uv run python -m tools.upgrade_matrix down      # remove the database containers
```

Narrow either step with `--releases 3.0.0,4.0.0`, `--engines mariadb` and `--jobs N`.

## Fixtures

`build` runs each release's published image (`alembic upgrade head`, as the
container does at start) on an empty database, fills the result, and stores a
native dump, a tar of `/romm/{assets,resources,config}` and a manifest under
`<fixtures>/<engine>/<release>/`. Releases with byte-identical migration files
share one image run and are filled apart, each with its own seed.

When a release cannot migrate an empty database on an engine, its fixture is the
nearest older one after that release's image tried to upgrade it, finished or
not. The manifest says so in `upgraded_from` and `own_migrations_failed`.

- `--charset latin1 --collation latin1_swedish_ci` builds databases with that
  default, in a separate folder. Pass the same options to `run`.
- `--via 3.0.0,3.10.3,4.9.2` builds databases installed as the first release and
  upgraded in turn by the real images of the others and of each `--releases`
  entry. A schema that grew this way can differ from a fresh install. It starts
  from the first release's plain fixture, so build that one before.

## Runs

`run` restores each fixture into a scratch database, runs the upgrade in the
checkout and compares every row, column and stored file with what was there
before. `--command 'uv run python -m upgrade'` tests another upgrade command.
Servers default to the ones the fixtures were built on. `--server mariadb:13.1.2`
(repeatable) picks others, `--server-charset` and `--server-collation` change the
server's own defaults, and `--stock-binlog` keeps the binary logging that MySQL
ships enabled.

| Status  | Meaning                                                                |
| ------- | ---------------------------------------------------------------------- |
| `pass`  | at the newest revision, nothing missing, every mapped table loads      |
| `loss`  | at the newest revision, but `problems` lists what is missing or wrong  |
| `fail`  | the upgrade stopped; see `error`, `failing_revision` and `failing_sql` |
| `error` | the tool itself broke on this cell                                     |

A difference is a problem unless `compare.py` names it with the migration that
makes it on purpose. Add a rule there only for a deliberate change. `notices`
hold what the next library scan rebuilds, and never change the status.

Set `UPGRADE_MATRIX_PREFIX` to run two copies of the tool side by side.
