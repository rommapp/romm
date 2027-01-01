---
name: backend-development
description: Working on the RomM Python backend (backend/), a FastAPI app with SQLAlchemy 2.1, Alembic, RQ/Redis, and Socket.IO. Use when adding or changing API endpoints, handlers, ORM models, response schemas, metadata-provider adapters, background tasks, database migrations, or backend tests. Covers the layered architecture, conventions, auth/scopes, the OpenAPI→frontend type pipeline, and the uv/pytest/alembic/trunk workflow. Trigger on any work under backend/.
---

# RomM Backend: FastAPI / SQLAlchemy

Python 3.14+, FastAPI, SQLAlchemy 2.1 (PostgreSQL for new installs and local work; MariaDB/MySQL supported), Alembic, Redis + RQ for jobs/cache/sessions, Socket.IO for real-time. Managed with **uv**.

This file covers what every backend change needs. Read the reference for the area you're changing first:

| Working on                                                       | Read                                                         |
| ---------------------------------------------------------------- | ------------------------------------------------------------ |
| Containers, startup, workers, queues, scheduled and manual tasks | [`references/runtime.md`](references/runtime.md)             |
| Query SQL, gallery search, model relationships                   | [`references/database.md`](references/database.md)           |
| A slow request, the gallery cache, adding any cache              | [`references/caching.md`](references/caching.md)             |
| Credentials, scopes, grants, visibility, sessions                | [`references/auth.md`](references/auth.md)                   |
| Scans, metadata providers, hashing, title IDs, conversion        | [`references/library.md`](references/library.md)             |
| Socket events, netplay rooms, device installs                    | [`references/sockets.md`](references/sockets.md)             |
| Device and console save sync, RetroArch Cloud Sync               | [`references/sync.md`](references/sync.md)                   |
| Save channels, snapshots, the legacy save bridge                 | [`references/snapshots.md`](references/snapshots.md)         |
| `notify()`, webhooks, Apprise, email                             | [`references/notifications.md`](references/notifications.md) |

Facts that change with most pull requests live only in the code: routes and shapes in `endpoints/` (or `/api/docs`), columns in `models/`, scopes in `handler/auth/constants.py`, environment variables in `env.template`, `config.yml` keys in `examples/config.example.yml`, tasks in `tasks/registry.py`. Don't copy them into these files.

---

## Layered architecture: where code goes

```txt
endpoints/        FastAPI routers: request validation, response schemas, @protected_route scopes
endpoints/responses/  Pydantic response schemas (these shape the OpenAPI → frontend types)
endpoints/sockets/    Socket.IO event handlers
handler/          Business logic, decoupled from HTTP
  ├ auth/         HybridAuthBackend (session/basic/bearer/OIDC/client-token), scopes, CSRF/session middleware
  ├ database/     Per-entity CRUD handlers (db_rom_handler, db_user_handler, …), engine/session factory
  ├ metadata/     One handler per provider; normalizes + ranks by priority
  └ filesystem/   ROM/asset/firmware file I/O, hashing, archive extraction
adapters/services/  Typed external API clients (igdb.py + igdb_types.py, screenscraper.py, …)
models/           SQLAlchemy ORM models (BaseModel adds created_at/updated_at)
tasks/            RQ jobs, scheduled/ (cron) and manual/ (on-demand); base classes in tasks.py
config/           Env-var loading (__init__.py) + YAML config manager (singleton)
decorators/       @begin_session (DB session), @protected_route (auth + scopes)
exceptions/       Custom exception hierarchy
utils/ logger/    Shared helpers, structured logging
alembic/          Migrations (env.py + versions/)
```

**Endpoint → handler → (database | metadata | filesystem) → models/adapters.** Endpoints stay thin: validate, enforce scopes, call handlers, serialize via a response schema. Don't put business logic or raw queries in endpoints.

### Islands

An island is a feature kept apart from the layers on purpose. It lives in `islands/<name>/`, where its handler modules, `endpoints.py` or an `endpoints/` package (the router), `responses.py` (the schemas) and `tasks.py` sit together with an `owners.yaml`. A larger island groups its handler modules into folders by layer, as streaming does with `containers/`, `sync/` and `sessions/`, snapshots with `content/` and `legacy/`, and notification channels with `delivery/`. Its tests go in `tests/islands/<name>/`, where the shared fixtures in `tests/conftest.py` still apply. Models and migrations stay in `models/` and `alembic/`. An island's database handler lives in the island and creates its own instance there, even when other code uses it; that code imports it from the island. Streaming, conversion, snapshots, music, netplay and notification channels are islands so far.

## Conventions

- **Naming:** Classes `PascalCase`; functions/vars `snake_case`; constants `UPPER_SNAKE_CASE`; private `_prefixed`.
- **DB sessions:** decorate handler methods with `@begin_session`; it injects and manages the SQLAlchemy session/transaction. Don't open sessions ad hoc.
- **Async:** I/O-bound endpoints and tasks use `async/await`. The shared `httpx2` client comes from a context var (`utils/context.py`), not a new client per call. Provider adapters send through `send_request` in `adapters/services/provider_http.py`.
- **Imports:** stdlib → third-party → local; explicit (no wildcards); `TYPE_CHECKING` blocks to break circular imports.
- **Errors:** raise the custom exceptions in `exceptions/` (e.g. `RomNotFoundInDatabaseException`), not bare `HTTPException`, where a typed one exists.
- **Validation/SSRF:** sanitize filenames/paths before filesystem use (`utils/`); paths are rooted at `LIBRARY_BASE_PATH`/`RESOURCES_BASE_PATH`/`ASSETS_BASE_PATH` from config.
- **Statement types:** type a statement by its columns, as SQLAlchemy 2.1 does: `Select[Rom]`, `Row[int, str]`, not 2.0's `Select[tuple[Rom]]`. A helper that takes a select of any shape uses `Select[*tuple[Any, ...]]`; `Select[Any]` means one column.
- **Engine-specific query SQL:** reach for a portable SQLAlchemy expression first. If the engines need different SQL, build both with `DialectCase(postgresql=..., mysql=...)` from `utils/sql_dialect.py` (or add a helper or `@compiles` construct there) rather than branching on `ROMM_DB_DRIVER` in a handler. `@compiles(..., "mysql")` alone misses MariaDB; use `_compiles_on_mysql_family`. Pin each spelling in tests by compiling for `MARIADB_DIALECT`/`POSTGRESQL_DIALECT` from `tests/sql_dialects.py`.

## API conventions

- **Base URL** `/api`. The OpenAPI schema is the contract: the frontend generates its types from it (`npm run generate:branch`).
- **Registration.** Every authenticated route is registered through `@protected_route(router.<method>, path, [scopes])` in `decorators/auth.py`, which adds the bearer and Basic security dependencies and checks the scopes. A route that answers callers with no credential (login, token, password reset, invite, pairing, heartbeat, public config, the RetroArch WebDAV router) is registered with the bare router and checks its caller itself.
- **Trailing slashes.** `utils/router.APIRouter` registers each path with and without a trailing slash instead of redirecting.
- **Lists in requests.** Type them with `BulkIds`, `ValueList` or `QueryValues` from `utils/validation.py`, which cap the length and drop repeats; `test_request_lists.py` fails on a list with no maximum. Resolve the rows in one query, and run the database work of an `async def` route in `asyncio.to_thread`.
- **Pagination.** `PageParams` (`limit`, `offset`) through the `PAGE_QUERY` dependency, returning a `LimitOffsetPage` (`items`, `total`, `limit`, `offset`); both live in `endpoints/responses/base.py`. Routes with a smaller page cap subclass `PageParams` (`MusicPageParams`, `AuditPageParams`).
- **Hidden reads as missing.** A rom, platform or firmware hidden from the caller answers exactly as a missing id would (see [`references/auth.md`](references/auth.md)).
- **Chunked uploads.** Large ROM uploads go through `/api/roms/upload/start`, chunk `PUT`s, then `complete` or `cancel` (`endpoints/roms/upload.py`).
- **Audit trail.** Events are written by `handler/audit_handler.record()` after an action succeeds, and a failure to write never fails the action. A ROM content fetch is a `rom.download`, or a `rom.player_load` when the in-browser player marks it `purpose=play`; a fetch whose Range starts past byte 0, or that the same caller made in the last 10 minutes, isn't recorded. A failed login keeps the attempted name only when an account has it. The client address comes from `X-Forwarded-For` only when the connection is from a proxy in `FORWARDED_ALLOW_IPS`.

## Auth & scopes

- Two roles (`models/user.py`): `admin` bypasses every permission check, and `user` gets its access from a permission group plus per-user overrides.
- Two layers apply to every request: coarse scopes on the credential (`Scope` in `handler/auth/constants.py`), then entity and action grants checked in the endpoint (`handler/auth/dependencies.py`).
- Any route, task or socket event that reaches a ROM, platform or firmware also checks visibility. See [`references/auth.md`](references/auth.md).
- Protect routes with `@protected_route(router.<method>, "<path>", [Scope.X])`. The frontend mirrors these scopes; keep them aligned.

## Adding things

- **Endpoint:** add the route in the right `endpoints/*` router, a response schema in `endpoints/responses/`, enforce scopes, delegate to a handler. If the response shape changes, the frontend must regenerate types (below).
- **Model / schema change:** edit `models/`, then create a migration (below). Update the matching response schema so OpenAPI stays accurate.
- **Metadata provider:** add a typed client in `adapters/services/<name>.py` (+ `<name>_types.py`) and a `handler/metadata/<name>_handler.py` that normalizes into the common shape and slots into the priority order.
- **Background job:** declare its `TaskSpec` (title, schedule, queue, timeout, implementation path) in `tasks/registry.py`, then subclass `Task`/`PeriodicTask` in `tasks/scheduled/` or `tasks/manual/` and pass that spec to `super().__init__`. The cron process and the RQ worker parents read only the registry, so keep it free of task code.
- **Telling a user something happened:** `notify()` / `notify_admins()` in `handler/notification_handler.py`, from a request or a worker. A `NotificationKind` is translated client-side from `data` (add its describer and locale keys); for anything else pass a free-form kind with `title`/`body`/`link`.

## Database migrations (Alembic)

Migrations must work on **MariaDB, MySQL, and PostgreSQL** (CI runs `alembic upgrade head` on MariaDB and PostgreSQL; see `.github/workflows/migrations.yml`). On PostgreSQL, queries and migrations must work on version 16 without branching on the server version. When a newer feature would do the job clearly better, follow "The PostgreSQL minimum" in [`references/database.md`](references/database.md) instead of working around it silently. Use batch mode / DB-specific SQL where needed; mirror existing migrations in `alembic/versions/`.

```bash
cd backend
uv run alembic revision --autogenerate -m "short description"   # generate, then HAND-REVIEW the file
uv run alembic upgrade head                                     # apply
uv run alembic downgrade -1                                     # verify the downgrade works
```

Always review autogenerated migrations: they miss server-default/enum/index nuances and cross-dialect differences. The `virtual_collections` DB view is excluded from migrations.

### Migration hygiene (recurring review fixes)

- **Numbering collides on rebase.** Two open branches both pick the next number. When you rebase onto `master` and find your `0102_*` already taken, rename the file, update `revision`, and re-chain `down_revision` onto the migration that actually precedes it now. Then run `alembic upgrade head` on a fresh DB to confirm the chain is linear.
- **Use the builtin idempotency flags, not manual introspection.** `op.create_table(..., if_not_exists=True)` and `create_index(..., if_not_exists=True)` over `inspect(conn).get_table_names()` guards wrapping the whole block. Reserve `inspect()` for what the flags can't express.
- **A released revision must survive a partial run.** MySQL/MariaDB auto-commit each DDL statement while alembic only stamps on success, so a revision that dies partway leaves its earlier statements behind and the next start replays it from the top. Guard every step, and filter raw `op.execute("ALTER TABLE ...")` strings against `utils.database.column_names` where the flags cannot reach. `tests/test_migrations.py` pins the replays.
- **Edit an unreleased migration in place.** If the migration hasn't shipped in a tag yet, change it rather than stacking a fixup migration on top. Only released migrations are immutable.
- **Don't ship a data backfill you can avoid.** A rewrite-every-row migration to normalize values the parser now handles is a maintenance liability. Prefer fixing the parser and letting the next scan converge, unless stale rows are actually user-visible and unrecoverable.
- **A new `roms` column goes through `utils/roms_columns.py`.** Declare it in the catalog there and have the revision call `ensure_roms_columns()`; the first revision that runs on a database adds every catalog column the table lacks in one `ALTER TABLE`. `roms` carries a FULLTEXT index and JSON blobs per provider, so each separate `ALTER TABLE roms` copies the whole table, minutes per copy on a scraped library. The revision's downgrade drops its own column with `if_exists=True`; `0108`'s downgrade calls `drop_roms_columns()` and removes whatever of the catalog a chain that stopped short still carries.
- **Prefer a generated column plus an index over a join** when a field exists only to sort or filter (see `generated_first_release_date`), and say so in the model's `__table_args__` rather than in prose.
- **Pass `nullable=` on every database-filled column.** A `mapped_column(server_default=FetchedValue())` left to infer it from `Mapped[...]` is one autogenerate never compares, so declare it to match the DDL (MariaDB forces generated columns nullable). `tests/test_migrations.py` enforces it.

## OpenAPI → frontend types

FastAPI serves the schema at `GET /openapi.json`. The frontend regenerates its TypeScript types from it:

```bash
# in frontend/
npm run generate:branch   # serves this checkout's backend and writes src/__generated__/
npm run generate          # the same, from whatever backend is running on :3000
```

**Any change to a response schema or route signature should be followed by `npm run generate:branch` + a frontend typecheck.**

## Run, test, lint

```bash
cd backend
uv run python3 main.py            # run (migrations auto-apply on startup)
uv run pytest <path/file>         # tests - affected files only, NEVER the whole suite
uv run pytest -n auto <dir>       # same, in parallel; use for directories, not single files
```

- Tests: pytest + pytest-asyncio, isolated per `pytest-xdist` worker (per-worker DBs); `fakeredis`; `pytest-recording` VCR cassettes mock external APIs; Hypothesis for property tests. Mirror the `backend/<area>/` layout under `backend/tests/`. First-time test DB setup: `docker exec -i romm-db-dev sh -c 'psql -U "$POSTGRES_USER" -d postgres' < backend/romm_test/setup_postgresql.sql`.
- **Lint / format run through Trunk** (ruff, black, isort, bandit): `trunk fmt && trunk check`. CI enforces Trunk on every PR. Never bypass with `--no-verify`.
- **Type-check with mypy**, outside Trunk so it sees the project's packages: `uv run mypy --config-file ../.trunk/configs/mypy.ini .` from `backend/`. CI's `mypy.yml` requires zero errors. The config is `strict = True` minus the flags it lists as not yet clean: every function outside `tests/` needs full annotations, every `# type: ignore` names its error code, and a name is imported from the module that defines it, not one that merely imports it.
- Persist test rows with the `make_*` factories in `tests/factories.py` (ROMs, saves, states, screenshots, firmware, client tokens), passing only the columns the test cares about. Ruff's `TID251` bans calling the handlers' `add_*` directly in tests.
- New/changed logic needs a test; new endpoints need endpoint tests.
