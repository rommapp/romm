import random
from datetime import datetime, timedelta
from typing import Any

from tools.seeding.chance import Ids, rand_hex, rand_past

from models.device import SyncMode
from models.sync_session import SyncSessionStatus

DEVICE_CLIENTS = [
    ("Web", "web", "1.0.0"),
    ("muOS", "grout", "2.3.1"),
    ("Android", "argosy-launcher", "0.9.4"),
    ("Steam Deck", "emudeck", "2.1.0"),
    ("ROCKNIX", "knulli-sync", "1.4.2"),
]


def devices_and_tokens(
    rng: random.Random, ids: Ids, user_ids: list[int], now: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, list[str]]]:
    devices, tokens = [], []
    user_devices: dict[int, list[str]] = {uid: [] for uid in user_ids}
    for uid in user_ids:
        for _ in range(rng.randint(1, 3)):
            did = rand_hex(rng, 16)
            user_devices[uid].append(did)
            plat, client, ver = rng.choice(DEVICE_CLIENTS)
            seen = rand_past(rng, now, 30)
            devices.append(
                {
                    "id": did,
                    "user_id": uid,
                    "name": f"{plat} device",
                    "platform": plat,
                    "client": client,
                    "client_version": ver,
                    "ip_address": f"192.168.{rng.randint(0, 255)}.{rng.randint(2, 254)}",
                    "mac_address": ":".join(rand_hex(rng, 1) for _ in range(6)),
                    "hostname": f"host-{rand_hex(rng, 3)}",
                    "client_device_identifier": rand_hex(rng, 8),
                    "sync_mode": rng.choice(list(SyncMode)),
                    "sync_enabled": True,
                    "sync_config": None,
                    "last_seen": seen,
                    "created_at": rand_past(rng, now),
                    "updated_at": seen,
                }
            )
        tid = ids.take("client_tokens")
        tokens.append(
            {
                "id": tid,
                "user_id": uid,
                "name": "default token",
                "hashed_token": rand_hex(rng, 32),
                "scopes": "me.read roms.read assets.read assets.write",
                "enabled": True,
                "expires_at": None,
                "last_used_at": rand_past(rng, now, 5),
                "device_id": user_devices[uid][0] if user_devices[uid] else None,
                "created_at": rand_past(rng, now),
                "updated_at": now,
            }
        )
    return devices, tokens, user_devices


def sync_session_rows(
    rng: random.Random,
    ids: Ids,
    user_devices: dict[int, list[str]],
    now: datetime,
) -> list[dict[str, Any]]:
    rows = []
    all_device_ids = [(uid, d) for uid, ds in user_devices.items() for d in ds]
    for _ in range(min(len(all_device_ids) * 2, 2000)):
        uid, dev = rng.choice(all_device_ids)
        ssid = ids.take("sync_sessions")
        started = rand_past(rng, now, 30)
        planned = rng.randint(0, 50)
        completed = rng.randint(0, planned)
        rows.append(
            {
                "id": ssid,
                "device_id": dev,
                "user_id": uid,
                "status": rng.choice(list(SyncSessionStatus)),
                "initiated_at": started,
                "completed_at": started + timedelta(seconds=rng.randint(1, 600)),
                "operations_planned": planned,
                "operations_completed": completed,
                "operations_failed": planned - completed,
                "error_message": None,
                "created_at": started,
                "updated_at": now,
            }
        )
    return rows
