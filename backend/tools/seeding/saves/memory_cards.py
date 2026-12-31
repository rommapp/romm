import uuid
from pathlib import Path

from sqlalchemy import Connection
from tools.seeding.database import Insert, next_id, table
from tools.seeding.files import PREFIX, label, seed_name, write_new

from handler.filesystem import fs_asset_handler
from models.base import with_file_name_parts
from models.container_adoption import AdoptionOutcome
from models.user import User
from utils.memory_cards import content_hash_of_bytes

CARD_EMULATORS = ("pcsx2", "dolphin")


def memory_cards(
    conn: Connection, insert: Insert, users: list[int], assets: Path | None
) -> None:
    cards, versions = [], []
    card_id = next_id(conn, "memory_cards")
    version_id = next_id(conn, "memory_card_versions")
    for user_id in users:
        for emulator in CARD_EMULATORS:
            cards.append(
                {
                    "id": card_id,
                    "user_id": user_id,
                    "emulator": emulator,
                    "name": f"{PREFIX} card {card_id}",
                    "slot": 1,
                    "is_public": card_id % 5 == 0,
                }
            )
            for _ in range(2):
                name = seed_name(
                    "card",
                    version_id,
                    "bin",
                    emulator,
                    f"card-{card_id}",
                    f"user-{user_id}",
                )
                folder = fs_asset_handler.build_memory_cards_file_path(
                    User(id=user_id), emulator, card_id
                )
                content = label(
                    file=name,
                    kind="memory card",
                    id=version_id,
                    card_id=card_id,
                    user_id=user_id,
                    emulator=emulator,
                )
                versions.append(
                    {
                        "id": version_id,
                        "memory_card_id": card_id,
                        **with_file_name_parts({"file_name": name}),
                        "file_path": folder,
                        "file_size_bytes": len(content),
                        "content_hash": content_hash_of_bytes(content),
                        "missing_from_fs": False,
                    }
                )
                if assets:
                    write_new(assets / folder / name, content)
                version_id += 1
            card_id += 1
    insert(conn, table("memory_cards"), cards)
    insert(conn, table("memory_card_versions"), versions)


def container_adoption(conn: Connection, insert: Insert, user_id: int) -> None:
    adopted: AdoptionOutcome = "adopt"
    insert(
        conn,
        table("streaming_container_adoptions"),
        [
            {
                "container_key": f"{PREFIX}-{uuid.uuid4().hex}",
                "outcome": adopted,
                "decided_by_user_id": user_id,
            }
        ],
    )
