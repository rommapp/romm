import random
from datetime import datetime
from typing import Any, Final, NamedTuple

from tools.seeding.chance import Ids, rand_past

from models.user import Role

CHILD_AGE_LIMIT: Final = 10


class Persona(NamedTuple):
    role: Role
    about: str
    age_limit: int | None = None
    hide_unrated: bool | None = None


PERSONAS: Final = {
    "parent": Persona(Role.ADMIN, "admin, sees every ROM"),
    "child": Persona(
        Role.USER,
        f"age limit {CHILD_AGE_LIMIT}, unrated ROMs hidden",
        age_limit=CHILD_AGE_LIMIT,
        hide_unrated=True,
    ),
    "regular": Persona(Role.USER, "years of play, mostly on five games"),
}


def persona_rows(ids: Ids, pw_hash: str, now: datetime) -> list[dict[str, Any]]:
    """One account for each kind of person worth logging in as by hand."""
    rows = []
    for name, persona in PERSONAS.items():
        uid = ids.take("users")
        username = f"{name}_{uid}"
        rows.append(
            {
                "id": uid,
                "username": username,
                "hashed_password": pw_hash,
                "email": f"{username}@example.com",
                "enabled": True,
                "role": persona.role,
                "avatar_path": "",
                "last_login": now,
                "last_active": now,
                "ra_username": "",
                "ra_progression": {},
                "ui_settings": {"theme": "dark", "uiVersion": "v2"},
                "age_limit": persona.age_limit,
                "hide_unrated_roms": persona.hide_unrated,
                "created_at": now,
                "updated_at": now,
            }
        )
    return rows


def user_rows(
    rng: random.Random, ids: Ids, count: int, pw_hash: str, now: datetime
) -> list[dict[str, Any]]:
    rows = []
    for i in range(count):
        uid = ids.take("users")
        # Suffix with the assigned id so usernames/emails never collide with
        # rows already in the target database.
        if i == 0:
            username, role = f"admin_{uid}", Role.ADMIN
        else:
            username, role = f"user_{uid}", Role.USER
        created = rand_past(rng, now)
        rows.append(
            {
                "id": uid,
                "username": username,
                "hashed_password": pw_hash,
                "email": f"{username}@example.com",
                "enabled": True,
                "role": role,
                "avatar_path": "",
                "last_login": rand_past(rng, now, 30),
                "last_active": rand_past(rng, now, 7),
                "ra_username": "",
                "ra_progression": {},
                "ui_settings": {
                    "theme": rng.choice(["dark", "light"]),
                    "uiVersion": rng.choice(["v1", "v2"]),
                },
                "age_limit": None,
                "hide_unrated_roms": None,
                "created_at": created,
                "updated_at": created,
            }
        )
    return rows
