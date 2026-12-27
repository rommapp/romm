# Processes, startup and background jobs

## Container processes

The image runs several processes, supervised by [s6-overlay](https://github.com/just-containers/s6-overlay) as PID 1. Service definitions live in `docker/s6-overlay/`, and `s6-rc` starts them in dependency order:

```text
romm-init            oneshot   banner, OTEL detection, ROMM_AUTH_SECRET_KEY, sync folder checks
  └── romm-valkey        longrun   internal cache (skipped when REDIS_HOST is set)
      └── romm-valkey-ready    oneshot   polls 127.0.0.1:6379
          └── romm-migrations      oneshot   python3 -m upgrade
              └── romm-startup         oneshot   startup.py
                  ├── romm-gunicorn        longrun   ASGI server
                  │   └── romm-gunicorn-ready  oneshot   polls DEV_PORT
                  │       └── romm-nginx           longrun   reverse proxy on ROMM_PORT
                  ├── romm-rq-worker       longrun   high, default and low queues
                  ├── romm-rq-scan-worker  longrun   scans queue
                  ├── romm-rq-streaming-worker  longrun   streaming queue (only with streaming enabled)
                  ├── romm-rq-cron         longrun   periodic tasks from tasks/cron_config.py
                  ├── romm-watcher         longrun   (ENABLE_RESCAN_ON_FILESYSTEM_CHANGE)
                  └── romm-sync-watcher    longrun   (ENABLE_SYNC_FOLDER_WATCHER)
```

Behaviour worth knowing:

- **A failed startup step exits the container** (`S6_BEHAVIOUR_IF_STAGE2_FAILS=2`). An unreachable database at boot is normal when the daemon's restart policy starts containers before their dependencies, so migrations fail, the container exits non-zero, and the restart policy retries.
- **A crashed service is restarted on its own**, without taking the rest of the container down. Its leftover children are swept first (`finish`), so a replacement can rebind the port a hard-killed parent's workers were still holding.
- **Gunicorn imports the app once and forks its workers from it** (`WEB_SERVER_PRELOAD`, on by default), so they share its memory. Importing the app must not open a connection or start a thread, which `tests/test_api_import_is_fork_safe.py` pins, and anything holding a per-process identity is renewed after the fork (`docker/gunicorn/gunicorn.conf.py`, `os.register_at_fork` in `handler/socket_handler.py`).
- **Shutdown is bounded.** Each service has 10 seconds to stop (`timeout-kill`) before SIGKILL is sent to its whole process group (`flag-timeout-killpg`), so no process can hold PID 1 open indefinitely.

Optional services have no conditional mechanism in `s6-rc`: they start, check their environment variable, and take themselves down with `s6-svc -O` when disabled.

Running with a read-only root filesystem requires `/run` to be mounted **exec**, since s6 executes its generated stage scripts from there.

s6 must be PID 1, so the container can't run under `--init` (`init: true` in Compose). A non-root user under `no-new-privileges` boots in s6's single-uid mode, because the image ships `/run` world-writable. Dropping every capability without `no-new-privileges` stops `s6-overlay-suexec`, which is setuid root, at boot, so set both.

## Startup

```text
1. python3 -m upgrade            # Back up, migrate, check, and undo on failure
2. startup.main()                # Async startup tasks
   ├── Clear stale delayed scans and legacy scheduler keys
   ├── Drop metadata stores an older release left, and queue their rebuild
   └── Build the fixture store (MAME, ScummVM, console serials, known BIOS)
3. uvicorn.run("main:app")       # Start ASGI server
   └── FastAPI lifespan
       ├── Create the SSRF-guarded httpx2.AsyncClient
       ├── Create the HowLongToBeat client (browser TLS, HLTB origin only)
       └── Store in app.state + context vars
```

## Upgrades

`backend/upgrade/` wraps `alembic upgrade head` in the container. When there is something to migrate, it:

1. writes a backup of RomM's tables through the app's own connection, and reads it back to verify it;
2. records the step in a marker table in the database, so the next start knows where a killed one stopped;
3. migrates in a child process, then checks that the models can read the result;
4. on a failure, or at the next start after a kill, puts the tables and the moved files back.

The backup holds the database, not the library or the asset files. A migration that moves, copies or edits files goes through `upgrade.files` (`move_all`, `copy_all`, `edited`), which writes a journal the undo reads. A file touched any other way can't be put back.

Before the first migration, `upgrade/charset.py` converts latin1 and utf8mb3 text to utf8mb4 on MariaDB and MySQL.

To test a migration against filled databases from old releases, use `backend/tools/upgrade_matrix/` (see its README). `scripts/rehearse-upgrade.sh` upgrades a throwaway copy of one dump.

## Middleware order

Registered in `main.py`. Starlette runs the last-registered middleware outermost, so a request passes through them in this order:

```text
Request → Context Vars → Session (Redis) → Authentication → CSRF → Upload size limits → CORS → Endpoint
```

## Job queues

Jobs run on RQ (`handler/redis_handler.py`):

| Queue             | Use Case                                       |
| ----------------- | ---------------------------------------------- |
| `high_prio_queue` | Urgent operations                              |
| `default_queue`   | Standard background work                       |
| `low_prio_queue`  | Cleanups, conversions, metadata refreshes      |
| `scan_queue`      | Library scans, consumed by a worker of its own |
| `streaming_queue` | Reaper, exit saves; worker if streaming is on  |

## Scheduled tasks

Scheduled tasks are declared in `tasks/registry.py` and registered with RQ's cron scheduler by `tasks/cron_config.py`, which the `rq cron` process loads at start. The registry holds each task's `TaskSpec` (title, schedule, queue, timeout) and the dotted path to the `Task` that runs it, which `get_task` imports only when a job runs. The scheduler, the tasks API and the worker's failure reporting read specs alone, so they never load task code. A task is registered only when it is enabled and has a cron string, so turning one off takes effect at the next restart, with nothing to unschedule. Each task's toggle and default schedule are in its spec and in `env.template`. Delayed jobs, which is how the filesystem watcher defers a rescan, are released by the worker itself (`--with-scheduler`).

Everything is registered on `low_prio_queue`. A scan is registered as a dispatch job that enqueues the real scan onto `scan_queue`, because cron can attach no failure callback and a scan needs one to report a worker that died mid-scan.

## Manual tasks

A manual task is started with `POST /api/tasks/run/{task_name}`, which enqueues it on `low_prio_queue` and answers 503 when no live worker is listening on that queue. A spec marked `destructive` asks for a typed confirmation before the UI runs it, and one marked `single_instance` answers 409 while a job of it is queued or running.

`convert_library` is both destructive and single-instance; [library.md](library.md) covers what it converts and when it deletes originals.

`cleanup_orphaned_resources` skips the cleanup when the database reports no platforms at all while artwork is still on disk, since that usually means the database is unavailable rather than the library being empty. Pass `{"force": true}` as the request body to clean up a genuinely emptied library.

## File serving

In production, endpoints answer with an nginx `X-Accel-Redirect` header (`utils/nginx.py`), so nginx serves the file from disk without passing bytes through Python. With `DEV_MODE=true` they answer with a direct `FileResponse`.

## Redis keys

Each key's prefix and TTL are set where it is written; grep for the prefix to find its owner.
