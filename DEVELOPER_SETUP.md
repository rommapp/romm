<!-- trunk-ignore-all(markdownlint/MD024) -->

# Setting up RomM for development

On Windows, develop inside [WSL](https://learn.microsoft.com/windows/wsl/install). The frontend dev dependencies include `@posthog/coherence`, which installs only on Linux and macOS, so `npm install` fails on native Windows.

## Option 1: Using Docker

If you prefer to use Docker for development, you can set up RomM using the provided Docker Compose configuration. This method simplifies the setup process by encapsulating all dependencies within Docker containers.

### Environment setup

#### Create the mock structure with at least one rom and empty config for manual testing

```sh
mkdir -p romm_mock/library/roms/switch
touch romm_mock/library/roms/switch/metroid.xci
mkdir -p romm_mock/resources
mkdir -p romm_mock/assets
mkdir -p romm_mock/config
touch romm_mock/config/config.yml
```

#### Copy env.template to .env and fill the variables

```sh
cp env.template .env
```

```dotenv
ROMM_BASE_PATH=/app/romm
DEV_MODE=true
```

#### Build the image

```sh
docker compose build  # or `docker compose build --no-cache` to rebuild from scratch
```

The image builds on the same Alpine base as the production image. `frontend/node_modules` lives in an anonymous volume that outlives the container, so after a rebuild that changes dependencies or the base image, recreate it with `docker compose up -d --renew-anon-volumes`.

#### Spin up the Docker containers

```sh
docker compose up -d
```

And you're done! You can access the app at `http://localhost:3000`. Any changes made to the code will be automatically reflected in the app thanks to the volume mounts.

#### Optional stacks

Two extra stacks sit in their own files, since most work needs neither. Both join the dev stack's network, so bring `docker compose up -d` up first.

```sh
docker compose -f docker-compose.oidc.yml up -d       # Authentik, for OIDC work
docker compose -f docker-compose.streaming.yml up -d  # webstation, for streaming work
```

Authentik listens on `http://localhost:9001`; point RomM at it with the `OIDC_*` variables in `.env`. Follow the [Authentik guide](https://docs.romm.app/latest/administration/oidc/authentik/) to set up the provider, including its email property mapping. Without that mapping, Authentik reports emails as unverified and RomM refuses every login. Authentik can't skip major releases when it upgrades, so if it fails to start after a version bump, reset it with `docker compose -f docker-compose.oidc.yml down -v`, which deletes your local Authentik configuration.

The webstation image is amd64-only and several GB; it reads `romm_mock/webstation` for emulator configs and BIOS, and its `BROKER_SECRET` follows `STREAMING_BROKER_SECRET` from `.env`.

## Option 2: Manual setup

### Environment setup

#### - Create the mock structure with at least one rom and empty config for manual testing

```sh
mkdir -p romm_mock/library/roms/switch
touch romm_mock/library/roms/switch/metroid.xci
mkdir -p romm_mock/resources
mkdir -p romm_mock/assets
mkdir -p romm_mock/config
touch romm_mock/config/config.yml
```

#### - Copy env.template to .env and fill the variables

```sh
cp env.template .env
```

#### - Install system dependencies

```sh
# https://mariadb.com/docs/skysql-previous-release/connect/programming-languages/c/install/#Installation_via_Package_Repository_(Linux):
sudo apt install libmariadb3 libmariadb-dev libpq-dev

# Build and configure RAHasher (optional)
# This is only required to calculate RA hashes
# Users on macOS can skip this step as RAHasher is not supported
git clone --recursive https://github.com/RetroAchievements/RALibretro.git
cd ./RALibretro
git checkout 1.8.3
git submodule update --init --recursive
make HAVE_CHD=1 -f ./Makefile.RAHasher
cp ./bin64/RAHasher /usr/bin/RAHasher
```

#### - Install python dependencies

`scripts/dev-setup.sh` installs the pinned uv, Python, and Node versions plus the backend and frontend dependencies in one step, and is safe to rerun. On systems without `apt-get`, install the MariaDB and PostgreSQL client headers yourself first. To do it by hand instead, follow the steps below.

You'll need uv installed

<https://docs.astral.sh/uv/getting-started/installation/>

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then create the virtual environment and install the dependencies using uv:

```sh
uv venv
source .venv/bin/activate
uv sync --all-extras --dev
```

#### - Spin up the database and other services

```sh
docker compose up -d
```

The dev database is PostgreSQL. To develop against MariaDB instead, run your own server, set `ROMM_DB_DRIVER=mariadb`, `DB_HOST` and `DB_PORT=3306` in `.env`, and create the test database with `backend/romm_test/setup.sql`. Tests default to PostgreSQL whatever `.env` says, so run them with `ROMM_DB_DRIVER=mariadb DB_PORT=3306 uv run pytest`. If your `.env` still selects MariaDB from an earlier checkout, set `ROMM_DB_DRIVER=postgresql` and `DB_PORT=5432`.

#### - Run the backend

_Migrations will be run automatically when running the backend._

```sh
cd backend
uv run python3 main.py
```

#### - Run the task workers

A manual task run is refused, and a scheduled job stays queued, until an RQ worker listens on its queue; scans, push-pull syncs and streaming teardowns each have a worker of their own. Each command is a foreground process, so run them in separate terminals. `-c config` reads the Redis connection from the same `REDIS_*` settings in `.env` the backend uses.

```sh
cd backend
uv run rq worker -c config --worker-class handler.jobs.worker.RomMWorker --with-scheduler high default low
```

```sh
cd backend
uv run rq worker -c config --worker-class handler.jobs.worker.RomMWorker --with-scheduler scans
```

```sh
cd backend
uv run rq worker -c config --worker-class handler.jobs.worker.RomMWorker --with-scheduler sync
```

```sh
cd backend
uv run rq worker -c config --worker-class handler.jobs.worker.PreloadingWorker --with-scheduler streaming
```

`--with-scheduler` releases delayed jobs, such as the rescans the filesystem watcher waits out, so each worker needs it. The recurring schedule is registered by the RQ cron process, which the workers then execute:

```sh
cd backend
uv run rq cron -c config tasks.cron_config
```

### Setting up the frontend

#### - Install node.js dependencies

```sh
cd frontend
# npm version >= 9 needed
npm install
```

#### - Create symlink to resources

Vite serves cover art, screenshots and manuals from `assets/romm/resources`. The link target resolves from the link's own folder, hence the three levels up:

```sh
mkdir -p assets/romm
ln -s ../../../romm_mock/resources assets/romm/resources
```

#### - Run the frontend

```sh
npm run dev
```

#### - Storybook (v2 components)

Component docs and visual QA for `frontend/src/` (port 6006):

```sh
npm run storybook
npm run storybook:test   # play() + axe on every v2 story, in headless Chromium
```

`storybook:test` (and `npm run test`, which includes it) needs Playwright's Chromium: run `npx playwright install chromium` once.

For responsive layouts, use the viewport toolbar presets from `.storybook/rommViewports.ts`.

#### - Optional: local frontend against a remote RomM

To run `npm run dev` or `npm run preview` against another RomM instance (for example a home server with a full library), set `DEV_PROXY_TARGET` in the repo-root `.env` to its origin, such as `https://romm.example.com`. Vite then proxies `/api`, `/ws` and `/assets/romm` there instead of the local backend. Leave it empty to keep the default `http://127.0.0.1:${DEV_PORT}`. The remote's TLS certificate must be valid. Sign in with a username and password: OIDC login does not work through the proxy, because the identity provider redirects to the remote's `OIDC_REDIRECT_URI`, so the session never reaches localhost.

## Seeding a test library

Seeding gives developers and agents a library to build, test and benchmark against. With it you can:

- Browse a gallery that's lumpy like a real one: odd cover shapes (`--image-fidelity 2`), a few giant platforms and a long tail.
- Poke through saves, states, save channels and memory cards (all fake, so don't try to boot one).
- Listen to test soundtracks, including a Mario Kart themed Amen Break.
- Log in as a kind of person: an admin (`parent_N`), an age-limited user (`child_N`) or someone with years of play (`regular_N`).
- Stress queries and scans, and turn up `--roms` when you want it big.

The seeder writes to the database and folders your `.env` names, and `--wipe` empties tables, so point them at something you can throw away. Seriously, it is intended to be for testing, so don't point it at anything with a name and face.

```sh
cd backend
uv run tools/generate_test_data.py --help
uv run tools/generate_test_data.py --wipe
uv run tools/generate_test_data.py --wipe --image-fidelity 2
uv run tools/generate_test_data.py --wipe --roms 500
```

`--help` is the complete reference. Log in as `admin_1` with the password `password`.

A seed that was cut off leaves a partial library. `--check` says whether the last one finished. To benchmark a long play history, pass `--regular-sessions 100000`.

When the seeder finishes, it prints a `branching saves` address. Open it, switch to the timeline view, and watch one playthrough fork. Who uses the flair to burn the bridge? Where did they make their first mistake?\*

\* **Otto**, with the flare gun. I'd call giving it to him the first mistake: one save earlier you could have kept it and left by boat, so that's the last good fork to load. You could argue it was pulling Otto out of the cellar at all, but that's a cold thing to put in writing. _This note was written by Claude Sonnet 5.6, using Claude Code._

```text
Time to seed, in seconds (s)

--wipe --roms 500            ████████████ 10 s
--wipe                       ████████████████████████████ 24 s
--wipe --image-fidelity 2    ████████████████████████████████ 27 s
```

The times are from one run each on a 16-core machine with MariaDB.

### - Where the files go

```text
romm_mock/                 /app/romm inside Docker
├── resources/   107 MB    covers and screenshots   --resources-path
├── assets/       38 MB    saves and states         --assets-path
└── library/      11 MB    stub game files          --library-path
```

Sizes are for `--wipe`. With `--image-fidelity 2`, `resources/` grows to 550 MB. To see the covers in the UI, [create the resources symlink](#--create-symlink-to-resources).

`--wipe` never deletes files. Empty these folders before you reseed, or a scan may pick up old games.

## Setting up the linter

We use [Trunk](https://trunk.io) for linting, which combines multiple linters and formatters with sensible defaults and a single configuration file. You'll need to install the Trunk CLI to use it.

### - Install the Trunk CLI

```sh
curl https://get.trunk.io -fsSL | bash
```

Alternative installation methods can be found [in their docs](https://docs.trunk.io/check/usage#install-the-cli). On commit, the linter will run automatically. To run it manually, use the following commands:

```sh
trunk fmt
trunk check
```

Type checking runs separately from Trunk, against the project's own environment. CI type-checks the whole backend on every backend change; to run it locally:

```sh
cd backend
uv run mypy --config-file ../.trunk/configs/mypy.ini .
```

**Failing to install and run the linter will result in a failed CI check, which won't allow us to merge your PR.**

## Test setup

### - Create the test user and database

```sh
docker exec -i romm-db-dev sh -c 'psql -U "$POSTGRES_USER" -d postgres' < backend/romm_test/setup_postgresql.sql
```

### - Run tests

_Migrations will be run automatically when running the tests._

```sh
cd backend
# path or test file can be passed as argument to test only a subset
uv run pytest [path/file]
# or run the following command to run all tests, one worker per CPU core
uv run pytest -n auto
```

_Each `-n` worker gets its own database (`romm_test_gw0`, `romm_test_gw1`, ...), created on demand; the setup script grants the test user the rights to create them. On MariaDB, a new worker database is copied from `romm_test_template_<digest>`, which the run migrates once and keeps for later runs. The digest covers `alembic/`, `models/` and `utils/`, so editing any of them builds a new template. To migrate from scratch, drop both the worker databases and the template. On a machine with many cores, cap the workers with `--maxprocesses 4` (CI's count) to keep the load on the database down. A serial run of the whole suite takes 20+ minutes. Drop `-n auto` when debugging with `--pdb` or `-s`, which don't work under parallel workers._
