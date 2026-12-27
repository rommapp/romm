# Notifications and notification channels

## Notifications (`handler/notification_handler.py`)

Each user has persistent notifications, which are kept until dismissed and pushed live to the user's `user:{id}` socket room. Backend code sends one the same way from the web process or a worker:

```python
await notify(user.id, NotificationKind.SCAN_COMPLETED, NotificationLevel.SUCCESS, stats)
await notify_admins("custom", NotificationLevel.WARNING, title="Disk almost full")
```

A `NotificationKind` is translated by the client from `data`; a new one needs a describer in `frontend/src/app/utils/notifications.ts` and locale keys. Until then, or for a one-off, pass any other kind with `title`, `body`, `link` and `icon`. Both helpers log and swallow failures, so a job never fails over reporting itself.

A client may send its own notification through `POST /api/notifications`, carrying `title`, `body`, `icon` (`mdi-*`) and `link`, which must be a path inside RomM. RomM's own `kind`s are reserved; any other (`custom`, `argosy.sync_done`) is shown as sent.

A task reports its success from `run_task_by_name`. Its failure is reported by `report_task_failure`, an exception handler `RomMWorker` installs, so a timeout, a killed work horse or a dead worker also sends a notification, for cron runs as well as manual ones. The handler can run in the worker parent, so it enqueues `notify_task_failure` on the default queue rather than loading the notification stack there.

## Notification channels (`app/islands/notification_channels/`)

Each user forwards their own notifications to other services. A channel is one of three types:

- `apprise`: any of the 100+ services [Apprise](https://github.com/caronc/apprise#supported-notifications) reaches, set up through that service's own fields. Only admins can use it, since Apprise opens its own connections and bypasses the SSRF guard. The owner's role is checked again at every delivery, so a demoted admin's channel fails until it turns off.
- `webhook`: RomM's own JSON payload (below), POSTed to an http(s) URL.
- `email`: a plain-text email over the server's SMTP, to an address confirmed with a 6-digit code first.

A channel filters by minimum level and by topic (`scans`, `tasks`, `streaming`, `account`, `custom`); every stored notification that passes goes out in its own RQ job, retried at 30 s, 2 min and 10 min. A channel that fails 10 deliveries in a row turns itself off and tells its owner.

The routes live in `endpoints/`. Everything outbound sits in `delivery/`: the RQ job (`jobs.py`), one sender per type (`apprise.py`, `webhook.py`) and the shared message rendering (`messages.py`). Email goes through `handler/email_handler.py`.

The Apprise catalog comes from Apprise's own plugin details: URL tokens become fields, options become advanced fields, and a field is required only when every URL template of its service needs it. A channel stores its service and fields sealed, and each delivery builds the URL from the template those fields fill. Schemas that act on the host (`syslog`, `dbus`, `windows`...), FCM, and options Apprise reads from a local file are not offered. Apprise follows no redirects and doesn't retry, and its timeouts are capped at 10 s to connect and 15 s to read. The API returns the fields that aren't secret and names the secrets; on an edit, a secret left out of the request is kept and an empty one is removed, but a kept secret never follows the channel to another destination.

Only an admin's webhooks may reach private addresses; everyone else's go through the SSRF guard (`utils/ssrf.py`). A webhook delivery gets 15 s in all, and only the start of an error response's body is read. Links are absolute only when `ROMM_BASE_URL` is shareable.

```json
{
  "event": "notification",
  "id": 42,
  "kind": "scan_completed",
  "level": "success",
  "title": "Scan completed",
  "body": "3 new games",
  "url": "https://romm.example.com/scan",
  "data": { "new_roms": 3 },
  "actor": null,
  "created_at": "2026-09-23T12:00:00+00:00"
}
```

With a secret, a webhook adds `X-RomM-Signature: sha256=<hex HMAC-SHA256 of the body>`. Email needs `SMTP_HOST` and `SMTP_FROM`; the heartbeat's `NOTIFICATIONS.EMAIL_ENABLED` says whether it's set up. Channel configs are sealed with a key derived from `ROMM_AUTH_SECRET_KEY`, so rotating it means entering their URLs and secrets again.
