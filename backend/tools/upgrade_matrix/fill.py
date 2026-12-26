"""Fills a freshly migrated old database, and its files, with an untidy invented library.

Every builder returns rows for the union of the columns any release had. Only the
columns the database at hand has are inserted, so one builder serves every release.
"""

import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import sqlalchemy as sa
from tools.upgrade_matrix.values import (
    AWKWARD_TITLES,
    EMULATORS,
    JSON_NULL,
    LANGUAGES,
    PLATFORMS,
    REGIONS,
    Values,
)

type Row = dict[str, Any]

JSON_COLUMNS = frozenset(
    """igdb_metadata moby_metadata ss_metadata ra_metadata launchbox_metadata
    hasheous_metadata flashpoint_metadata hltb_metadata gamelist_metadata manual_metadata
    steam_metadata demozoo_metadata pouet_metadata csdb_metadata regions languages tags
    path_screenshots url_screenshots files ra_progression ui_settings filter_criteria
    rom_ids path_covers_small path_covers_large sync_config capabilities labels
    archive_members audio_meta locked_fields playlist_title_ids data topics
    content_hashes removed_at reasons pinned_media""".split()
)
# Written by the migrations' own triggers or rebuilt by a scan, never by hand.
DERIVED_TABLES = frozenset(
    """alembic_version roms_facets rom_identity_keys roms_search rom_sibling_groups
    rom_similarity virtual_collection_roms""".split()
)
ENGLISH_ARTICLE = re.compile(r"^(the|a|an)\s+")


@dataclass
class Library:
    """What has been inserted so far, for later tables to point at."""

    users: list[Row] = field(default_factory=list)
    platforms: list[Row] = field(default_factory=list)
    roms: list[Row] = field(default_factory=list)
    rom_files: list[Row] = field(default_factory=list)
    saves: list[Row] = field(default_factory=list)
    states: list[Row] = field(default_factory=list)
    collections: list[Row] = field(default_factory=list)
    devices: list[Row] = field(default_factory=list)


class Filler:
    """Writes one invented library into one database and one /romm tree."""

    def __init__(
        self, engine: sa.Engine, romm_dir: Path, seed: int, roms: int, charset: str
    ) -> None:
        self.engine = engine
        self.romm = romm_dir
        self.v = Values(seed)
        self.size = roms
        self.charset = charset
        self.meta = sa.MetaData()
        self.meta.reflect(engine)
        self.lib = Library()
        self.postgres = engine.dialect.name == "postgresql"
        self.skipped: dict[str, list[str]] = {}
        with engine.connect() as conn:
            version = conn.execute(sa.text("SELECT version_num FROM alembic_version"))
            self.revision = int(re.match(r"\d+", version.scalar_one())[0])  # type: ignore[index]
        for table in self.meta.tables.values():
            for column in table.columns:
                if column.name in JSON_COLUMNS or isinstance(column.type, sa.JSON):
                    json_type = type(column.type) if self.postgres else sa.JSON
                    column.type = json_type(none_as_null=True)  # type: ignore[call-arg]

    # -- plumbing ----------------------------------------------------------

    def gamelist(self) -> Any:
        """Gamelist metadata, without the zero dates that PostgreSQL refused in 0098 to 0104."""
        data = self.v.gamelist(self.v.chance(0.2))
        if self.postgres and 98 <= self.revision < 105 and isinstance(data, dict):
            if str(data.get("first_release_date")).startswith("0000"):
                data["first_release_date"] = None
        return data

    def has(self, table: str, column: str | None = None) -> bool:
        found = self.meta.tables.get(table)
        return found is not None and (column is None or column in found.columns)

    def _narrow(self, value: Any) -> Any:
        """Drop what the database's charset cannot hold, as the server would refuse it."""
        if isinstance(value, str) and self.charset != "utf8mb4":
            if self.charset == "utf8mb3":
                return "".join(c if ord(c) < 0x10000 else "?" for c in value)
            return value.encode("cp1252", errors="replace").decode("cp1252")
        return value

    def insert(self, name: str, rows: Iterable[Row]) -> list[Row]:
        table = self.meta.tables.get(name)
        rows = list(rows)
        if table is None or not rows:
            return []
        writable = [c for c in table.columns if c.computed is None]
        for column in writable:
            limit = getattr(column.type, "length", None)
            for row in rows:
                value = row.get(column.name)
                if isinstance(value, str):
                    value = self._narrow(value)
                    row[column.name] = value[:limit] if limit else value
        required = [
            c.name
            for c in writable
            if not c.nullable
            and c.server_default is None
            and not (c.primary_key and c.autoincrement is True)
            and any(row.get(c.name) is None for row in rows)
        ]
        if required:
            raise RuntimeError(f"{name} needs values for {required}")
        kept = [c.name for c in writable if any(c.name in row for row in rows)]
        unknown = [c.name for c in writable if c.name not in kept]
        if unknown:
            self.skipped[name] = unknown
        payload = [{key: row.get(key) for key in kept} for row in rows]
        with self.engine.begin() as conn:
            for start in range(0, len(payload), 200):
                conn.execute(sa.insert(table), payload[start : start + 200])
            if (
                self.postgres
                and "id" in kept
                and isinstance(table.c.id.type, sa.Integer)
            ):
                conn.execute(
                    sa.text(
                        f"SELECT setval(pg_get_serial_sequence('{name}', 'id'), "  # nosec B608
                        f"(SELECT MAX(id) FROM {name}))"
                    )
                )
        return rows

    def write(self, relative: str, content: str) -> None:
        path = self.romm / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def stamps(self, start_year: int = 2023) -> Row:
        created = self.v.when(start_year)
        updated = created + timedelta(seconds=self.v.rng.randint(0, 20_000_000))
        return {"created_at": created, "updated_at": updated}

    def enum(self, table: str, column: str, *preferred: str) -> str | None:
        """One of the `preferred` members the column's enum has."""
        if not self.has(table, column):
            return None
        members = getattr(self.meta.tables[table].c[column].type, "enums", preferred)
        known = [member for member in preferred if member in members]
        return self.v.pick(*known) if known else None

    # -- the library -------------------------------------------------------

    def run(self) -> Row:
        for step in (
            self.permission_groups, self.users, self.platforms, self.firmware, self.roms,
            self.rom_files, self.devices, self.assets, self.rom_user, self.notes,
            self.collections, self.smart_collections, self.tokens, self.sync, self.play_sessions,
            self.permissions, self.memory_cards, self.music, self.documents, self.messages,
            self.channels,
        ):  # fmt: skip
            step()
        self.config()
        with self.engine.connect() as conn:
            counts = {
                name: conn.execute(
                    sa.select(sa.func.count()).select_from(table)
                ).scalar_one()
                for name, table in sorted(self.meta.tables.items())
            }
        empty = [
            n for n, count in counts.items() if not count and n not in DERIVED_TABLES
        ]
        return {
            "revision": self.revision,
            "rows": counts,
            "empty_tables": empty,
            "columns_left_to_default": self.skipped,
        }

    def permission_groups(self) -> None:
        self.insert(
            "permission_groups",
            [
                {
                    "id": 50,
                    "name": "Kids 👶",
                    "description": "Only the family shelf",
                    "is_default": False,
                    "is_system": False,
                    "color": None,
                    **self.stamps(),
                }
            ],
        )

    def users(self) -> None:
        v = self.v
        native = self.has("permission_groups")
        roles = ("admin", "user") if native else ("ADMIN", "EDITOR", "VIEWER")
        names = [
            "admin", "zorblat", "Mossgate Family", "björk.k", "test@home.example",
            "o'dunnock", "disabled_user", "quillon", "用户九", "guest 2",
        ]  # fmt: skip
        if self.postgres:
            # PostgreSQL compares case, so it let both of these in.
            names.append("Zorblat")
        rows = []
        for index, name in enumerate(names):
            user_id = index + 1 if index < 5 else index + 7
            emails = (f"{index}@home.example", None, None, f"User{index}@Home.Example")
            role = roles[0] if index in (0, 3) else v.pick(*roles[1:])
            email = emails[index % 4]
            if email is None and self.revision < 30 and index == 1:
                # 3.7.0 stored a blank address as an empty string, once per unique index.
                email = ""
            avatar = ""
            if index % 3 == 0:
                folder = f"User:{user_id}".encode().hex()
                avatar = f"users/{folder}/profile/avatar.png"
                self.write(f"assets/{avatar}", f"avatar {user_id}")
            rows.append(
                {
                    "id": user_id,
                    "username": name,
                    # Accounts created through OIDC have no usable password.
                    "hashed_password": "" if index == 4 else f"$2b$12${v.hex(53)}",
                    "enabled": name != "disabled_user",
                    "role": role,
                    "avatar_path": avatar,
                    "email": email,
                    "last_login": None if index > 6 else v.when(),
                    "last_active": None if index > 7 else v.when(),
                    "ra_username": v.pick("", None, f"ra_{index}"),
                    "ra_progression": v.pick(None, {}, JSON_NULL),
                    "ui_settings": v.pick(
                        None, {}, {"theme": "dark", "cardSize": 3}, JSON_NULL
                    ),
                    "permission_group_id": 50 if index == 7 else None,
                    "oidc_issuer": "https://id.example" if index == 4 else None,
                    "oidc_sub": "Ab9-Sub" if index == 4 else None,
                    "age_limit": 12 if index == 7 else None,
                    "hide_unrated_roms": True if index == 7 else None,
                    **self.stamps(),
                }
            )
        self.lib.users = self.insert("users", rows)

    def platforms(self) -> None:
        v = self.v
        rows = []
        for index, (igdb_id, old, new, name, folder, extensions) in enumerate(
            PLATFORMS
        ):
            custom = index in (1, 5)
            rows.append(
                {
                    "id": index + 1 if index < 9 else index + 4,
                    "igdb_id": igdb_id,
                    "sgdb_id": None,
                    "moby_id": v.pick(None, 9 + index) if igdb_id else None,
                    "ss_id": v.pick(None, 14 + index),
                    "ra_id": v.pick(None, 2 + index),
                    "launchbox_id": v.pick(None, 25 + index),
                    "hasheous_id": v.pick(None, 60 + index),
                    "tgdb_id": v.pick(None, 3 + index),
                    "slug": new if self.revision >= 46 else old,
                    "fs_slug": folder,
                    "name": name,
                    "logo_path": v.pick("", None),
                    "category": v.pick(None, "Console"),
                    "generation": v.pick(None, 5),
                    "family_name": v.pick(None, "Brindle"),
                    "family_slug": v.pick(None, "brindle"),
                    "url": v.pick(None, "https://platforms.example/x"),
                    "url_logo": v.pick(None, "https://platforms.example/x.png"),
                    "aspect_ratio": v.pick("2 / 3", "1 / 1", "16 / 11"),
                    "custom_name": f"My {name} ✨" if custom else v.pick(None, ""),
                    "missing_from_fs": index == 11,
                    "igdb_slug": old if igdb_id else None,
                    "extensions": extensions,
                    **self.stamps(),
                }
            )
        self.lib.platforms = self.insert("platforms", rows)

    def firmware(self) -> None:
        v = self.v
        rows = []
        for index, platform in enumerate(self.lib.platforms[:6]):
            name = v.pick("bios.bin", "SCPH-0000 (Invented).BIN", "gba_bios.zip")
            rows.append(
                {
                    "id": index * 2 + 1,
                    "platform_id": platform["id"],
                    "file_name": name,
                    "file_name_no_tags": name.split(" (")[0],
                    "file_name_no_ext": name.rsplit(".", 1)[0],
                    "file_extension": name.rsplit(".", 1)[1],
                    "file_path": f"bios/{platform['fs_slug']}",
                    "file_size_bytes": v.pick(0, 16384, 524288),
                    "crc_hash": v.hex(8),
                    "md5_hash": v.hex(32),
                    "sha1_hash": v.hex(40),
                    "missing_from_fs": False,
                    "is_verified": False,
                    **self.stamps(),
                }
            )
        self.insert("firmware", rows)

    def _file_names(self, title: str, platform: Row) -> tuple[str, bool]:
        """A dump's file or folder name, and whether it is a folder of several files."""
        v = self.v
        stem = title.replace("/", "-").replace(": ", " - ")
        tags = "".join(
            f" ({tag})"
            for tag in (
                v.pick(*REGIONS, "USA, Europe"),
                v.pick("", "Rev 1", "En,Fr,De", "Beta"),
            )
            if tag
        )
        extra = v.pick("", "", "", " [!]", " [T+Eng 100%]", " (Disc 1)")
        if v.chance(0.18):
            return f"{stem}{tags}{extra}".strip(), True
        return f"{stem}{tags}{extra}.{v.pick(*platform['extensions'])}", False

    def _twins(self, row: Row, next_id: int) -> list[Row]:
        """Rows a clean generator would not make, but old schemas accepted."""
        name = row["fs_name"]
        twins = []
        if self.revision < 91:
            # Two scans at once inserted the same file twice.
            twins.append(name)
        if name.lower() != name:
            # Two files Linux tells apart, which a case-insensitive collation does not.
            twins.append(name.lower())
        if self.postgres or self.revision < 91 or self.revision >= 126:
            return [
                {**row, "fs_name": twin, "id": next_id + i}
                for i, twin in enumerate(twins)
            ]
        return []

    def _with_names(self, row: Row, multi: bool) -> Row:
        name = row["fs_name"]
        match = re.search(r"\.(([a-z]+\.)*\w+)$", name)
        stem = name[: match.start()] if match and not multi else name
        extension = match[1] if match and not multi else ""
        no_tags = re.split(r"\(([^)]+)\)|\[([^]]+)\]", stem)[0].strip()
        sort_key = ENGLISH_ARTICLE.sub("", (row["name"] or "").lower()).strip()
        row |= {
            "fs_name_no_tags": no_tags,
            "fs_name_no_ext": stem,
            "fs_extension": extension,
            "full_path_hash": hashlib.sha256(
                f"{row['fs_path']}/{name}".encode()
            ).hexdigest(),
            "name_sort_key": re.sub(r"\d+", lambda m: m[0].zfill(12), sort_key)[:500],
        }
        if row["name"] is None or not row["matched"]:
            row["name"] = no_tags if self.revision < 18 else name
        for new, old in (
            ("fs_name", "file_name"), ("fs_name_no_tags", "file_name_no_tags"),
            ("fs_name_no_ext", "file_name_no_ext"), ("fs_extension", "file_extension"),
            ("fs_path", "file_path"),
        ):  # fmt: skip
            row[old] = row[new]
        return row

    def roms(self) -> None:
        v = self.v
        rows: list[Row] = []
        seen: set[tuple[int, str]] = set()
        titles: list[str] = list(AWKWARD_TITLES)
        next_id = 1
        while len(rows) < self.size:
            # Deleted roms leave gaps.
            next_id += v.pick(1, 1, 1, 2, 7)
            platform = v.pick(*self.lib.platforms[:-3], *self.lib.platforms[:3])
            sibling = v.pick(*rows) if rows and v.chance(0.2) else None
            title = (
                sibling["name"] if sibling else (titles.pop() if titles else v.title())
            )
            if sibling and v.chance(0.7):
                platform = next(
                    p for p in self.lib.platforms if p["id"] == sibling["platform_id"]
                )
            fs_name, multi = self._file_names(title, platform)
            if (platform["id"], fs_name.lower()) in seen:
                continue
            row = self._rom(next_id, title, fs_name, multi, platform, sibling)
            copies = self._twins(row, next_id + 1) if v.chance(0.04) else []
            for entry in (row, *copies):
                seen.add((platform["id"], entry["fs_name"].lower()))
                rows.append(self._with_resources(self._with_names(entry, multi)))
            next_id += len(copies)
        if self.revision < 18:
            # A file named only by its tags left 3.0 and 3.1 searching for, and storing, "".
            platform = self.lib.platforms[0]
            row = self._rom(next_id + 1, "", "(Unknown).z64", False, platform, None)
            rows.append(
                self._with_resources(self._with_names({**row, "matched": False}, False))
            )
        self.lib.roms = self.insert("roms", rows)

    def _rom(
        self,
        rom_id: int,
        title: str,
        fs_name: str,
        multi: bool,
        platform: Row,
        sibling: Row | None,
    ) -> Row:
        v = self.v
        matched = v.chance(0.75)
        ids: Row = {
            key: v.rng.randint(1, 400_000) if matched and v.chance(0.6) else None
            for key in (
                "igdb_id", "moby_id", "ss_id", "ra_id", "launchbox_id", "hasheous_id",
                "tgdb_id", "hltb_id", "steam_id", "demozoo_id", "sgdb_id",
            )
        }  # fmt: skip
        if sibling and sibling["matched"] and matched:
            ids |= {key: sibling[key] for key in ids}
        elif matched:
            ids["igdb_id"] = ids["igdb_id"] or v.rng.randint(1, 400_000)
        matched = any(ids.values())
        # Before 0066 an unmatched Flashpoint id was stored as "".
        blank = "" if self.revision < 66 else None
        return {
            "id": rom_id,
            **ids,
            "matched": matched,
            "multi": multi,
            "platform_id": platform["id"],
            "fs_name": fs_name,
            "fs_path": f"roms/{platform['fs_slug']}",
            "fs_size_bytes": v.pick(0, 524288, 5_368_709_120),
            "file_size_bytes": v.pick(0, 524288, 5_368_709_120),
            "name": title,
            "slug": v.pick(None, "", f"slug-{rom_id}") if matched else v.pick("", None),
            "summary": v.pick(
                None, "", 'A tale of 🐉 & "quotes".\nSecond line.', "x" * 9000
            ),
            "revision": v.pick("", None, "1", "A"),
            "version": v.pick("", None, "1.0.2"),
            "regions": v.some(REGIONS, 2),
            "languages": v.some(LANGUAGES, 2),
            "tags": v.pick([], ["Beta"], ["!", "T+Eng 100%"], None),
            "crc_hash": v.pick("", None, v.hex(8)),
            "md5_hash": v.pick("", None, v.hex(32)),
            "sha1_hash": v.pick("", None, v.hex(40)),
            "ra_hash": v.pick("", None, v.hex(32)),
            "flashpoint_id": v.uuid() if v.chance(0.1) else v.pick(None, blank),
            "gamelist_id": v.pick(None, None, str(rom_id * 3)),
            "libretro_id": v.pick(None, None, v.hex(40)),
            "igdb_metadata": v.igdb(ids["igdb_id"] is not None),
            "moby_metadata": v.moby(ids["moby_id"] is not None),
            "ss_metadata": v.ss(ids["ss_id"] is not None),
            "ra_metadata": v.ra(ids["ra_id"] is not None),
            "launchbox_metadata": v.launchbox(ids["launchbox_id"] is not None),
            "hasheous_metadata": v.hasheous(ids["hasheous_id"] is not None),
            "hltb_metadata": v.hltb(ids["hltb_id"] is not None),
            "flashpoint_metadata": v.flashpoint(v.chance(0.1)),
            "gamelist_metadata": self.gamelist(),
            "manual_metadata": v.manual(),
            "steam_metadata": v.steam(ids["steam_id"] is not None),
            "demozoo_metadata": v.scene(ids["demozoo_id"] is not None),
            "missing_from_fs": v.chance(0.08),
            "is_physical": False,
            "title_id": v.pick(None, None, "0100ABCD12340000"),
            "save_target_layout": None,
            "locked_fields": v.pick(None, [], ["name"]),
            **self.stamps(),
        }

    def _resource_dir(self, row: Row) -> tuple[str, str]:
        """The rom's folder under /romm/resources, on disk and as the database spells it."""
        if self.revision < 19:
            slug = next(
                p["slug"] for p in self.lib.platforms if p["id"] == row["platform_id"]
            )
            # A "/" in the name nests one folder deeper, as the old code did.
            return f"{slug}/{row['name']}", f"{slug}/{quote(row['name'])}"
        folder = f"{row['platform_id']}/{row['id']}"
        return (folder, folder) if self.revision < 22 else (f"roms/{folder}",) * 2

    def _with_resources(self, row: Row) -> Row:
        v = self.v
        # Empty strings until 3.8, None later.
        nothing = "" if self.revision < 33 else None
        row |= {
            "path_cover_s": nothing,
            "path_cover_l": nothing,
            "url_cover": nothing,
            "path_screenshots": [],
            "url_screenshots": [],
            "path_manual": nothing,
            "url_manual": nothing,
        }
        uploaded = not row["matched"] and v.chance(0.1) and row["name"]
        if not row["matched"] and not uploaded:
            return row
        disk, stored = self._resource_dir(row)
        if len(max(disk.split("/"), key=len).encode()) > 255 or v.chance(0.1):
            return row
        extension = v.pick("png", "png", "jpg", "webp") if uploaded else "png"
        gone = v.chance(0.04)
        for size, column in (("small", "path_cover_s"), ("big", "path_cover_l")):
            row[column] = f"{stored}/cover/{size}.{extension}"
            if not gone:
                self.write(
                    f"resources/{disk}/cover/{size}.{extension}", f"{disk} {size}"
                )
        if uploaded:
            return row
        thumb = "t_thumb" if self.revision < 41 else "t_1080p"
        row["url_cover"] = f"https://images.example/{thumb}/{v.hex(8)}.jpg"
        shots = range(v.rng.randint(0, 3))
        row["path_screenshots"] = [f"{stored}/screenshots/{i}.jpg" for i in shots]
        row["url_screenshots"] = [
            f"https://images.example/t_thumb/{i}.jpg" for i in shots
        ]
        for i in shots:
            self.write(f"resources/{disk}/screenshots/{i}.jpg", f"{disk} shot {i}")
        if self.has("roms", "path_manual") and v.chance(0.1):
            row["path_manual"] = f"{stored}/manual/{row['id']}.pdf"
            row["url_manual"] = "https://media.example/manual.pdf"
            self.write(
                f"resources/{disk}/manual/{row['id']}.pdf", f"manual {row['id']}"
            )
        return row

    def rom_files(self) -> None:
        v = self.v
        if self.has("roms", "files"):
            self._legacy_files()
            return
        rows: list[Row] = []
        for rom in self.lib.roms:
            folder = f"{rom['fs_path']}/{rom['fs_name']}"
            names: list[tuple[str, str, str | None]] = [
                (rom["fs_path"], rom["fs_name"], None)
            ]
            if rom["multi"]:
                names = [
                    (folder, f"{rom['fs_name_no_tags'][:80]} (Disc {i}).bin", None)
                    for i in range(1, v.rng.randint(2, 5))
                ]
                extras = (
                    ("dlc", "DLC", "pack.zip"), ("manual", "MANUAL", "manual.pdf"),
                    ("soundtrack", "SOUNDTRACK", "01 - Títle.flac"),
                    ("walkthrough", "WALKTHROUGH", "guide.txt"),
                )  # fmt: skip
                for sub, kind, extra in extras:
                    if v.chance(0.4) and self.enum("rom_files", "category", kind):
                        names.append((f"{folder}/{sub}", extra, kind))
            elif v.chance(0.03):
                # Rows a crashed scan left without any file.
                names = []
            for path, name, category in names:
                audio = category == "SOUNDTRACK"
                rows.append(
                    {
                        "id": len(rows) * 2 + 1,
                        "rom_id": rom["id"],
                        "file_name": name,
                        "file_path": path,
                        "file_size_bytes": v.pick(0, 524288, 5_368_709_120),
                        "last_modified": v.pick(None, 1700000000.123456, 0.0),
                        "crc_hash": v.pick("", None, v.hex(8)),
                        "md5_hash": v.pick("", None, v.hex(32)),
                        "sha1_hash": v.pick("", None, v.hex(40)),
                        "ra_hash": v.pick("", None, v.hex(32)),
                        "chd_sha1_hash": v.pick(None, None, v.hex(40)),
                        "category": category,
                        "missing_from_fs": v.chance(0.03),
                        "archive_members": v.pick(
                            None, JSON_NULL, [{"name": "a", "size": 1}]
                        ),
                        "audio_meta": (
                            self._audio(rom) if audio else v.pick(None, JSON_NULL)
                        ),
                        **self.stamps(),
                    }
                )
        self.lib.rom_files = self.insert("rom_files", rows)

    def _audio(self, rom: Row) -> Row | None:
        v = self.v
        return v.pick(
            {
                "file_mtime": 1700000000.5,
                "file_size": 1234,
                "title": v.pick("Main Theme", None, "タイトル"),
                "artist": "A. Brightwater",
                "album": None,
                "year": v.pick("1998", "1998-03-01", "", None),
                "genre": None,
                "track": v.pick("1/12", "3", None),
                "disc": None,
                "duration_seconds": v.pick(61.25, None),
                "has_embedded_cover": True,
                "cover_path": f"roms/{rom['platform_id']}/{rom['id']}/soundtrack/1.png",
            },
            {"file_mtime": 1700000000.5, "file_size": 0},
            {},
            None,
        )

    def _legacy_files(self) -> None:
        """Before 3.8 each rom listed its files in a JSON column."""
        table = self.meta.tables["roms"]
        with self.engine.begin() as conn:
            for rom in self.lib.roms:
                names = [f"{rom['name'][:40]} (Disc {i}).bin" for i in (1, 2, 3)]
                if self.revision < 25:
                    # Until 3.5 a list of names, left empty for a single file.
                    files: Any = names if rom["multi"] else []
                else:
                    files = [
                        {
                            "filename": self._narrow(name),
                            "size": self.v.pick(0, 524288, 5_368_709_120),
                            "last_modified": self.v.pick(None, 1700000000.123456),
                        }
                        for name in (names if rom["multi"] else [rom["fs_name"]])
                    ]
                    # A rom last scanned by an older release still has the older shape.
                    if self.v.chance(0.1):
                        files = names if rom["multi"] else []
                conn.execute(
                    sa.update(table).where(table.c.id == rom["id"]).values(files=files)
                )

    def devices(self) -> None:
        v = self.v
        rows = [
            {
                "id": v.uuid(),
                "user_id": user["id"],
                "name": v.pick(None, "Steam Deck", "Living room 📺"),
                "platform": v.pick(None, "android", "linux"),
                "client": v.pick(None, "argosy", "grout"),
                "client_version": v.pick(None, "1.2.3"),
                "ip_address": v.pick(None, "192.0.2.10", "2001:db8::1"),
                "mac_address": v.pick(None, "00:00:5e:00:53:01"),
                "hostname": v.pick(None, "deck"),
                "sync_mode": self.enum("devices", "sync_mode", "API", "PUSH_PULL"),
                "sync_enabled": v.chance(0.8),
                "last_seen": v.pick(None, v.when()),
                "sync_config": v.pick(None, JSON_NULL, {"save_directories": []}),
                "client_device_identifier": v.pick(None, v.hex(16)),
                "capabilities": None,
                **self.stamps(),
            }
            for user in self.lib.users[:6]
            for _ in range(2)
        ]
        self.lib.devices = self.insert("devices", rows)

    def _asset_dir(self, kind: str, user: Row, rom: Row, emulator: str | None) -> str:
        fs_slug = next(
            p["fs_slug"] for p in self.lib.platforms if p["id"] == rom["platform_id"]
        )
        parts = ["users", f"User:{user['id']}".encode().hex(), kind, fs_slug]
        if self.revision >= 40:
            parts.append(str(rom["id"]))
        if emulator:
            parts.append(emulator)
        return "/".join(parts)

    def _asset(self, asset_id: int, kind: str, user: Row, rom: Row, name: str) -> Row:
        v = self.v
        emulator = v.pick(*EMULATORS, None) if kind != "screenshots" else None
        path = self._asset_dir(kind, user, rom, emulator)
        content = f"{kind} {asset_id}"
        # Files a user removed by hand leave their row behind.
        gone = v.chance(0.03)
        if not gone:
            self.write(f"assets/{path}/{self._narrow(name)}", content)
        stem, extension = name.rsplit(".", 1)
        public = v.chance(0.1)
        return {
            "id": asset_id,
            "rom_id": rom["id"],
            "user_id": user["id"],
            "emulator": emulator,
            "file_name": name,
            "file_name_no_tags": re.split(r"[(\[]", stem)[0].strip(),
            "file_name_no_ext": stem,
            "file_extension": extension,
            "file_path": path,
            "file_size_bytes": len(content),
            "missing_from_fs": gone,
            "slot": v.pick(None, None, "autosave", "Slot 1", "slot 1"),
            "content_hash": v.pick(None, v.hex(32)),
            "origin_device_id": v.pick(None, *(d["id"] for d in self.lib.devices[:3])),
            "is_public": public,
            "is_favorite": v.chance(0.1),
            "labels": v.pick(None, [], ["100% run"]),
            "core": v.pick(None, "snes9x"),
            "is_gallery": v.chance(0.2),
            **self.stamps(),
        }

    def assets(self) -> None:
        v = self.v
        saves: list[Row] = []
        states: list[Row] = []
        shots: list[Row] = []
        # Several roms of one platform saved with one emulator, as anyone's library has.
        played = [rom for rom in self.lib.roms if v.chance(0.35)]
        for rom in played:
            for user in v.rng.sample(self.lib.users[:7], v.pick(1, 1, 2)):
                stem = rom["fs_name_no_ext"][:120].replace("/", "-") or "unnamed"
                stamp = v.when().strftime("%Y-%m-%d %H-%M-%S-%f")
                for rows, kind, extension in (
                    (saves, "saves", v.pick("srm", "sav")),
                    (states, "states", v.pick("state", "state1")),
                ):
                    if not v.chance(0.7):
                        continue
                    name = f"{stem} [{stamp}].{extension}"
                    row = self._asset(len(rows) * 2 + 1, kind, user, rom, name)
                    rows.append(row)
                    if v.chance(0.5):
                        shot = f"{name.rsplit('.', 1)[0]}.png"
                        entry = self._asset(
                            len(shots) + 1, "screenshots", user, rom, shot
                        )
                        link = "save_id" if kind == "saves" else "state_id"
                        entry[link] = row["id"]
                        if not any(
                            entry["file_path"] == s["file_path"]
                            and s["file_name"] == shot
                            for s in shots
                        ):
                            shots.append(entry)
        self.lib.saves = self.insert("saves", saves)
        self.lib.states = self.insert("states", states)
        self.insert("screenshots", shots)

    def rom_user(self) -> None:
        v = self.v
        rows: list[Row] = []
        for rom in self.lib.roms:
            for user in self.lib.users[:7]:
                if not v.chance(0.3):
                    continue
                rows.append(
                    {
                        "id": len(rows) + 1,
                        "rom_id": rom["id"],
                        "user_id": user["id"],
                        "note_raw_markdown": v.markdown() if v.chance(0.2) else "",
                        "note_is_public": v.chance(0.2),
                        "is_main_sibling": v.chance(0.1),
                        "last_played": v.pick(None, v.when()),
                        "backlogged": v.chance(0.2),
                        "now_playing": v.chance(0.1),
                        "hidden": v.chance(0.05),
                        "rating": v.pick(0, 0, 7, 10),
                        "difficulty": v.pick(0, 3),
                        "completion": v.pick(0, 55, 100),
                        "status": v.pick(
                            None, "INCOMPLETE", "FINISHED", "COMPLETED_100", "RETIRED"
                        ),
                        "ra_metadata": None,
                        **self.stamps(),
                    }
                )
        self.insert("rom_user", rows)
        if self.has("users", "ra_progression"):
            table = self.meta.tables["users"]
            ra_ids = [rom["ra_id"] for rom in self.lib.roms if rom["ra_id"]][:20]
            with self.engine.begin() as conn:
                conn.execute(
                    sa.update(table)
                    .where(table.c.id == 1)
                    .values(ra_progression=self.v.ra_progression(ra_ids))
                )

    def notes(self) -> None:
        v = self.v
        rows: list[Row] = []
        titles = ("My Note", "Walkthrough 🗺", "tips & 'tricks'")
        old_shape = self.has("rom_notes", "raw_markdown")
        for rom in self.lib.roms:
            for user in self.lib.users[:4]:
                # 3.2 kept a single, untitled note per rom and user.
                for title in titles[:1] if old_shape else titles:
                    if not v.chance(0.08):
                        continue
                    text = v.markdown()
                    rows.append(
                        {
                            "id": len(rows) + 1,
                            "rom_id": rom["id"],
                            "user_id": user["id"],
                            "title": title,
                            "content": text,
                            "raw_markdown": text,
                            "is_public": v.chance(0.3),
                            "tags": v.pick(None, [], ["boss"]),
                            "last_edited_at": v.when(),
                            **self.stamps(),
                        }
                    )
        self.insert("rom_notes", rows)

    def collections(self) -> None:
        v = self.v
        rows: list[Row] = []
        links: list[Row] = []
        ids = [rom["id"] for rom in self.lib.roms]
        names = (
            "Favourites",
            "favorites",
            "Kids",
            "90s 🔥 classics",
            "Kids",
            "Empty",
            "",
        )
        for index, name in enumerate(names):
            owner = self.lib.users[index % 4]
            collection_id = index * 2 + 1
            members = [] if name == "Empty" else v.rng.sample(ids, min(len(ids), 12))
            cover = None
            if index % 2:
                cover = f"collections/{collection_id}/cover"
                for size in ("small", "big"):
                    self.write(
                        f"resources/{cover}/{size}.png", f"collection {index} {size}"
                    )
            rows.append(
                {
                    "id": collection_id,
                    "name": name,
                    "description": v.pick(None, "", "Mine, don't touch"),
                    "path_cover_s": f"{cover}/small.png" if cover else v.pick(None, ""),
                    "path_cover_l": f"{cover}/big.png" if cover else v.pick(None, ""),
                    "url_cover": v.pick(None, ""),
                    # Deleted roms stayed listed while this was a JSON column.
                    "roms": [*members, 999_999],
                    "user_id": owner["id"],
                    "is_public": index in (2, 3),
                    "is_favorite": index < 2,
                    **self.stamps(),
                }
            )
            links += [
                {"collection_id": collection_id, "rom_id": rom_id, **self.stamps()}
                for rom_id in members
            ]
        if self.has("collections", "roms"):
            column = self.meta.tables["collections"].c.roms
            column.type = type(column.type)() if self.postgres else sa.JSON()
        self.lib.collections = self.insert("collections", rows)
        self.insert("collections_roms", links)

    def smart_collections(self) -> None:
        platform = self.lib.platforms[0]["id"]
        criteria: Sequence[Row] = (
            {"genres": ["Platform"], "favorite": True, "platform_id": platform},
            {"selected_genre": "Puzzle", "search_term": "zorblat", "order_by": "name"},
            {"collection_id": 5},
            {"collection_id": "not a number"},
            {},
        )
        self.insert(
            "smart_collections",
            [
                {
                    "id": index + 1,
                    "name": f"Smart {index} ✨",
                    "description": None,
                    "is_public": index == 1,
                    "filter_criteria": filters,
                    "user_id": self.lib.users[index % 3]["id"],
                    "rom_ids": [rom["id"] for rom in self.lib.roms[: index * 3]],
                    "rom_count": index * 3,
                    "path_covers_small": [],
                    "path_covers_large": [
                        "roms/1/1/cover/big.png?ts=2025-01-01 00:00:00"
                    ],
                    **self.stamps(),
                }
                for index, filters in enumerate(criteria)
            ],
        )

    def tokens(self) -> None:
        v = self.v
        linked = [device["id"] for device in self.lib.devices[:3]]
        self.insert(
            "client_tokens",
            [
                {
                    "id": index + 1,
                    "user_id": user["id"],
                    "name": v.pick("Playnite", "Grout on MiYoo 🎮"),
                    "hashed_token": v.hex(64),
                    "scopes": "me.read roms.read assets.read assets.write",
                    "expires_at": v.pick(None, v.when(2027)),
                    "last_used_at": v.pick(None, v.when()),
                    "device_id": linked[index] if index < len(linked) else None,
                    **self.stamps(),
                }
                for index, user in enumerate(self.lib.users[:6])
            ],
        )

    def sync(self) -> None:
        v = self.v
        if not self.lib.devices:
            return
        pairs = [
            (device, save)
            for save in self.lib.saves
            for device in self.lib.devices
            if device["user_id"] == save["user_id"] and v.chance(0.5)
        ]
        self.insert(
            "device_save_sync",
            [
                {
                    "device_id": device["id"],
                    "save_id": save["id"],
                    "last_synced_at": v.when(),
                    "is_untracked": v.chance(0.1),
                    "last_sync_hash": None,
                    "last_sync_server_hash": None,
                    **self.stamps(),
                }
                for device, save in pairs
            ],
        )
        self.insert(
            "sync_sessions",
            [
                {
                    "id": index + 1,
                    "device_id": device["id"],
                    "user_id": device["user_id"],
                    "status": self.enum(
                        "sync_sessions", "status", "COMPLETED", "FAILED"
                    ),
                    "initiated_at": v.when(),
                    "completed_at": v.pick(None, v.when()),
                    "operations_planned": 3,
                    "operations_completed": 2,
                    "operations_failed": 1,
                    "error_message": v.pick(None, "disk full 💾"),
                    **self.stamps(),
                }
                for index, device in enumerate(self.lib.devices)
            ],
        )

    def play_sessions(self) -> None:
        v = self.v
        rows = []
        for index in range(60):
            user = v.pick(*self.lib.users[:6])
            start = v.when()
            owned = [d["id"] for d in self.lib.devices if d["user_id"] == user["id"]]
            rows.append(
                {
                    "id": index + 1,
                    "user_id": user["id"],
                    "device_id": v.pick(None, *owned),
                    "rom_id": v.pick(None, *(rom["id"] for rom in self.lib.roms)),
                    "sync_session_id": v.pick(None, 1) if self.lib.devices else None,
                    "save_slot": v.pick(None, "autosave"),
                    "start_time": start,
                    "end_time": start + timedelta(minutes=index),
                    "duration_ms": index * 60_000,
                    **self.stamps(),
                }
            )
        self.insert("play_sessions", rows)

    def permissions(self) -> None:
        grants = (
            ("roms", "read", False), ("roms", "write", True), ("platforms", "delete", True),
            ("collections", "write", True),
        )  # fmt: skip
        self.insert(
            "permission_group_grants",
            [
                {
                    "id": 500 + index,
                    "group_id": 50,
                    "entity": entity,
                    "action": action,
                    "own_only": own,
                    **self.stamps(),
                }
                for index, (entity, action, own) in enumerate(grants)
            ],
        )
        self.insert(
            "user_permission_overrides",
            [
                {
                    "id": index + 1,
                    "user_id": self.lib.users[2]["id"],
                    "entity": entity,
                    "action": action,
                    "granted": True,
                    "own_only": own,
                    **self.stamps(),
                }
                for index, (entity, action, own) in enumerate(grants)
            ],
        )
        hidden = (
            ("roms", self.lib.roms[0]["id"], self.lib.users[1]["id"], None),
            ("platforms", self.lib.platforms[2]["id"], None, 50),
        )
        self.insert(
            "hidden_entities",
            [
                {
                    "id": index + 1,
                    "entity": entity,
                    "entity_id": entity_id,
                    "user_id": user_id,
                    "group_id": group_id,
                    **self.stamps(),
                }
                for index, (entity, entity_id, user_id, group_id) in enumerate(hidden)
            ],
        )

    def memory_cards(self) -> None:
        cards = [
            {
                "id": index + 1,
                "user_id": user["id"],
                "emulator": "pcsx2",
                "platform_id": self.lib.platforms[6]["id"] if index else None,
                "name": f"Mcd00{index}",
                "slot": index,
                "is_public": False,
                **self.stamps(),
            }
            for index, user in enumerate(self.lib.users[:3])
        ]
        versions = []
        for card in self.insert("memory_cards", cards):
            folder = f"User:{card['user_id']}".encode().hex()
            path = f"users/{folder}/memory_cards/pcsx2/{card['id']}"
            name = f"Mcd ({card['id']}).ps2"
            self.write(f"assets/{path}/{name}", f"card {card['id']}")
            versions.append(
                {
                    "id": card["id"],
                    "memory_card_id": card["id"],
                    "file_name": name,
                    "file_name_no_tags": "Mcd",
                    "file_name_no_ext": name[:-4],
                    "file_extension": "ps2",
                    "file_path": path,
                    "file_size_bytes": 6,
                    "missing_from_fs": False,
                    "content_hash": None,
                    **self.stamps(),
                }
            )
        self.insert("memory_card_versions", versions)

    def music(self) -> None:
        tracks = [row for row in self.lib.rom_files if row["category"] == "SOUNDTRACK"]
        # 0094 moved these out of `rom_files.audio_meta`.
        self.insert(
            "track_meta",
            [
                {
                    "rom_file_id": track["id"],
                    "rom_id": track["rom_id"],
                    "title": self.v.pick(None, "Main Theme"),
                    "artist": "A. Brightwater",
                    "year": self.v.pick(None, 1998),
                    "duration_seconds": self.v.pick(None, 61.25),
                    "has_embedded_cover": False,
                    "cover_path": None,
                    **self.stamps(),
                }
                for track in tracks
            ],
        )
        owner = self.lib.users[0]["id"]
        self.insert(
            "music_playlists",
            [
                {
                    "id": 1,
                    "name": "Chill ♫",
                    "description": None,
                    "is_public": True,
                    "user_id": owner,
                    **self.stamps(),
                }
            ],
        )
        self.insert(
            "music_playlist_tracks",
            [
                {
                    "id": index + 1,
                    "playlist_id": 1,
                    "rom_file_id": track["id"],
                    "position": index,
                    **self.stamps(),
                }
                for index, track in enumerate(tracks[:10])
            ],
        )
        self.insert(
            "music_favorite_tracks",
            [
                {"user_id": owner, "rom_file_id": track["id"], **self.stamps()}
                for track in tracks[:5]
            ],
        )

    def documents(self) -> None:
        guides = [row for row in self.lib.rom_files if row["category"] == "WALKTHROUGH"]
        self.insert(
            "rom_file_doc_meta",
            [
                {
                    "rom_file_id": guide["id"],
                    "rom_id": guide["rom_id"],
                    "source": self.enum(
                        "rom_file_doc_meta", "source", "UPLOAD", "GAMEFAQS"
                    ),
                    "source_url": None,
                    "author": "K. Quillon",
                    "title": None,
                    **self.stamps(),
                }
                for guide in guides
            ],
        )
        self.insert(
            "rom_file_user",
            [
                {
                    "id": index + 1,
                    "rom_file_id": guide["id"],
                    "user_id": self.lib.users[0]["id"],
                    "progress": 0.42,
                    "last_page": None,
                    "finished": False,
                    "last_read_at": self.v.when(),
                    **self.stamps(),
                }
                for index, guide in enumerate(guides[:20])
            ],
        )

    def messages(self) -> None:
        v = self.v
        user = self.lib.users[0]["id"]
        self.insert(
            "notifications",
            [
                {
                    "id": index + 1,
                    "user_id": user,
                    "actor_id": v.pick(None, user),
                    "kind": v.pick("scan_completed", "custom"),
                    "level": v.pick("info", "error"),
                    "title": v.pick(None, "Done 🎉"),
                    "body": None,
                    "link": None,
                    "icon": None,
                    "data": {"new_roms": index},
                    "read_at": v.pick(None, v.when()),
                    **self.stamps(),
                }
                for index in range(8)
            ],
        )
        self.insert(
            "notification_channels",
            [
                {
                    "id": 1,
                    "user_id": user,
                    "type": "webhook",
                    "name": "Hook",
                    "config": "sealed",
                    "min_level": "info",
                    "topics": v.pick(None, ["scans"]),
                    "enabled": True,
                    "consecutive_failures": 0,
                    **self.stamps(),
                }
            ],
        )
        self.insert(
            "audit_events",
            [
                {
                    "id": index + 1,
                    "occurred_at": v.when(),
                    "actor_kind": "user",
                    "actor_id": user,
                    "actor_name": "admin",
                    "action": v.pick("rom.download", "scan.start"),
                    "target_type": "rom",
                    "target_id": str(index),
                    "target_name": v.title(),
                    "ip_address": None,
                    "device_id": None,
                    "data": {},
                    **self.stamps(),
                }
                for index in range(20)
            ],
        )
        self.insert(
            "deleted_assets",
            [
                {
                    "id": 1,
                    "user_id": user,
                    "rom_id": self.lib.roms[0]["id"],
                    "slot": "autosave",
                    "content_hashes": [v.hex(32)],
                    "removed_at": {},
                    **self.stamps(),
                }
            ],
        )
        self.insert(
            "streaming_container_adoptions",
            [
                {
                    "id": 1,
                    "container_key": "docker:retro",
                    "outcome": "adopted",
                    "decided_by_user_id": user,
                    "decided_at": v.when(),
                    **self.stamps(),
                }
            ],
        )

    def channels(self) -> None:
        if not self.has("channels") or not self.lib.saves:
            return
        v = self.v
        native = self.postgres or "UUID" in str(self.meta.tables["channels"].c.id.type)
        for index, save in enumerate(self.lib.saves[:8]):
            rom = next(rom for rom in self.lib.roms if rom["id"] == save["rom_id"])
            text = v.uuid()
            channel_id = uuid.UUID(text) if native else text.replace("-", "")
            self.insert(
                "channels",
                [
                    {
                        "id": channel_id,
                        "user_id": save["user_id"],
                        "rom_id": rom["id"],
                        "platform_id": rom["platform_id"],
                        "target_file_hash": rom["sha1_hash"],
                        "target_file_name": rom["fs_name"],
                        "target_file_size": 1024,
                        "label": save["slot"] or "default",
                        "is_hardcore": False,
                        "is_public": save["is_public"],
                        **self.stamps(),
                    }
                ],
            )
            self.insert(
                "snapshots",
                [
                    {
                        "id": index + 1,
                        "user_id": save["user_id"],
                        "author_user_id": save["user_id"],
                        "rom_id": rom["id"],
                        "channel_id": channel_id,
                        "parent_snapshot_id": None,
                        "kind": self.enum("snapshots", "kind", "CHANNEL"),
                        "is_public": False,
                        "save_id": save["id"],
                        "digest": v.hex(64),
                        "is_hardcore": False,
                        **self.stamps(),
                    }
                ],
            )
            self.insert(
                "device_channel_sync",
                [
                    {
                        "device_id": device["id"],
                        "channel_id": channel_id,
                        "base_snapshot_id": index + 1,
                        "synced_at": v.when(),
                        "latest_known_id": index + 1,
                        **self.stamps(),
                    }
                    for device in self.lib.devices
                    if device["user_id"] == save["user_id"]
                ],
            )
            self.insert(
                "snapshot_pins",
                [
                    {
                        "snapshot_id": index + 1,
                        "user_id": save["user_id"],
                        **self.stamps(),
                    }
                ],
            )
            state = next(
                (s for s in self.lib.states if s["user_id"] == save["user_id"]), None
            )
            if state:
                self.insert(
                    "snapshot_states",
                    [
                        {
                            "snapshot_id": index + 1,
                            "core": "snes9x",
                            "slot": "1",
                            "state_id": state["id"],
                            **self.stamps(),
                        }
                    ],
                )
            for name, value in (("saves", {"channel_id": channel_id}),):
                table = self.meta.tables[name]
                with self.engine.begin() as conn:
                    conn.execute(
                        sa.update(table).where(table.c.id == save["id"]).values(value)
                    )

    def config(self) -> None:
        """The hand-edited config.yml people mount."""
        self.write(
            "config/config.yml",
            "# mine, keep the comments\n"
            "exclude:\n  platforms:\n    - 'ignored'\n"
            "system:\n  platforms:\n    gamecube: 'ngc'\n    ps: 'psx'\n"
            f"# {json.dumps('unicode ✓', ensure_ascii=False)}\n",
        )
        # Leftovers any volume collects.
        self.write("resources/.DS_Store", "junk")
        self.write("assets/README.txt", "put saves here")
