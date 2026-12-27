"""Decides whether an upgraded database still holds everything the old one did.

Any difference is a problem unless a rule below names it, with the reason the
migrations make it on purpose. Notices are derived data the next scan rebuilds.
"""

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tools.upgrade_matrix.snapshot import INVALID_JSON, Key, Row, Snapshot

EXAMPLES = 4
# Values that all mean "nothing here" across the releases.
EMPTY: tuple[Any, ...] = (None, "", [], {})

RENAMED_COLUMNS = {
    # 0033 renamed the rom's own path columns.
    ("roms", "file_name"): "fs_name",
    ("roms", "file_name_no_tags"): "fs_name_no_tags",
    ("roms", "file_name_no_ext"): "fs_name_no_ext",
    ("roms", "file_extension"): "fs_extension",
    ("roms", "file_path"): "fs_path",
}
DROPPED_COLUMNS = {
    ("roms", "multi"): "0033: derived from the rom's files",
    ("roms", "files"): "0033: became rom_files, checked apart",
    ("roms", "file_size_bytes"): "0033, 0049: recomputed from rom_files",
    ("collections", "roms"): "0034: became collections_roms, checked apart",
    ("platforms", "logo_path"): "0046: never read",
    ("rom_files", "audio_meta"): "0094: became track_meta, checked apart",
    ("smart_collections", "rom_count"): "0145: the length of rom_ids",
    ("rom_file_doc_meta", "rom_id"): "0145: the rom of its file",
    ("play_sessions", "sync_session_id"): "0135: never read",
    ("permission_groups", "is_system"): "0137: became system_key",
}
RETIRED_ARCADE = ("cps1", "cps2", "cps3", "model1", "system-32", "system16", "system32")

type Rule = Callable[[Row, Row, Any, Any], bool]


def _role(_: Row, after: Row, old: Any, new: Any) -> bool:
    return new == {"ADMIN": "admin", "EDITOR": "user", "VIEWER": "user"}.get(old)


def _own_only(_: Row, after: Row, old: Any, new: Any) -> bool:
    ownable = (
        "collections",
        "playlists",
        "assets",
        "devices",
        "streaming",
        "emulation",
    )
    return bool(old) and not new and after["entity"] not in ownable


def _slug(_: Row, after: Row, old: Any, new: Any) -> bool:
    if new == "arcade" and (old.lower() in RETIRED_ARCADE):
        return True
    return after.get("temp_old_slug") == old


def _moved(_: Row, __: Row, old: Any, new: Any) -> bool:
    return bool(old) and bool(new)


def _cover(_: Row, __: Row, old: Any, new: Any) -> bool:
    if not new:
        return "/cover/" not in str(old)
    return bool(old)


def _thumb(size: str) -> Rule:
    def rule(_: Row, __: Row, old: Any, new: Any) -> bool:
        if isinstance(old, list):
            return new == [url.replace("t_thumb", size) for url in old]
        return isinstance(old, str) and new == old.replace("t_thumb", size)

    return rule


# (table, column) to (rule, reason). A `_moved` file is checked by its content.
CHANGED_COLUMNS: dict[tuple[str, str], tuple[Rule, str]] = {
    ("roms", "search_titles"): (
        lambda *_: True,
        "0172: recomputed from the titles and the file name",
    ),
    ("users", "role"): (_role, "0092: groups replaced the viewer and editor roles"),
    ("platforms", "slug"): (_slug, "0046, 0155: renamed slugs"),
    ("platforms", "name"): (
        lambda _, __, old, new: (old, new)
        in (("Commodore 64", "Commodore 128"), ("Videopac G7000", "Videopac+ G7400")),
        "0143: corrected names",
    ),
    ("roms", "path_cover_s"): (_cover, "0019, 0022: moved. 0177: junk cleared"),
    ("roms", "path_cover_l"): (_cover, "0019, 0022: moved. 0177: junk cleared"),
    ("roms", "path_screenshots"): (
        lambda _, __, old, new: isinstance(new, list) and len(old) == len(new),
        "0019, 0022: moved, content checked apart",
    ),
    ("roms", "url_cover"): (_thumb("t_1080p"), "0041: larger covers"),
    ("roms", "url_screenshots"): (_thumb("t_720p"), "0041: larger screenshots"),
    ("saves", "file_path"): (_moved, "0040: moved, content checked apart"),
    ("states", "file_path"): (_moved, "0040: moved, content checked apart"),
    ("screenshots", "file_path"): (_moved, "0040: moved, content checked apart"),
    ("rom_files", "last_modified"): (
        lambda _, __, old, new: abs(old - new) <= abs(old) * 1e-5,
        "0117: widened from a 32-bit float",
    ),
    ("permission_groups", "name"): (
        lambda _, __, old, new: old == f"{new} (legacy)",
        "0137: renamed the built-in groups",
    ),
    ("permission_groups", "description"): (
        lambda _, after, ___, ____: bool(after["system_key"]),
        "0137: reworded the built-in groups",
    ),
    ("permission_group_grants", "own_only"): (_own_only, "0154: ownerless entities"),
    ("user_permission_overrides", "own_only"): (_own_only, "0154: ownerless entities"),
    ("user_permission_overrides", "granted"): (
        lambda before, _, __, new: bool(before["own_only"]) and not new,
        "0154: an own-only delete of something nobody owns never allowed anything",
    ),
    ("smart_collections", "rom_ids"): (
        lambda before, _, __, new: new == []
        and "collection_id" in (before["filter_criteria"] or {}),
        "0152: emptied until the next refresh",
    ),
    ("smart_collections", "path_covers_large"): (
        lambda before, _, __, new: new == []
        and "collection_id" in (before["filter_criteria"] or {}),
        "0152: emptied until the next refresh",
    ),
}


@dataclass
class Report:
    problems: list[Row] = field(default_factory=list)
    notices: list[Row] = field(default_factory=list)


class _Collector:
    def __init__(self) -> None:
        self.found: dict[str, list[Any]] = defaultdict(list)

    def add(self, kind: str, example: Any) -> None:
        self.found[kind].append(example)

    def summary(self) -> list[Row]:
        return [
            {"kind": kind, "count": len(items), "examples": items[:EXAMPLES]}
            for kind, items in sorted(self.found.items())
        ]


# Rows that say the same thing twice once their roms merge, by what makes them the same.
MERGEABLE = {
    "collections_roms": ("collection_id",),
    "rom_user": ("user_id",),
    "rom_notes": ("user_id", "title"),
}
# What a user set on two entries of one file, combined when 0091 merges them.
FOLDED_COLUMNS = {
    "is_main_sibling",
    "last_played",
    "backlogged",
    "now_playing",
    "hidden",
    "rating",
    "difficulty",
    "completion",
    "status",
}


def _broken(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(INVALID_JSON)


def _same(old: Any, new: Any) -> bool:
    if old == new:
        return True
    return any(old == e for e in EMPTY) and any(new == e for e in EMPTY)


class Comparison:
    def __init__(self, before: Snapshot, after: Snapshot) -> None:
        self.before = before
        self.after = after
        self.problems = _Collector()
        self.notices = _Collector()
        # An exact duplicate the upgrade merged, to the rom that stayed.
        self.merged: dict[Any, Any] = {}

    def run(self) -> Report:
        self._merged_roms()
        for table, rows in self.before.tables.items():
            if (
                table == "rom_notes"
                and rows
                and "raw_markdown" in next(iter(rows.values()))
            ):
                self._first_notes(rows)
            elif table not in self.after.tables:
                self.problems.add(f"table {table} is gone", len(rows))
            else:
                self._table(table, rows, self.after.tables[table])
        self._old_notes()
        self._members()
        self._rom_files()
        self._tracks()
        self._groups()
        self._stored_files()
        return Report(self.problems.summary(), self.notices.summary())

    # -- rows --------------------------------------------------------------

    def _merged_roms(self) -> None:
        def path(row: Row) -> tuple[Any, ...]:
            return tuple(
                row.get(new, row.get(old))
                for new, old in (
                    ("platform_id", ""),
                    ("fs_path", "file_path"),
                    ("fs_name", "file_name"),
                )
            )

        kept = {
            path(row): key[0]
            for key, row in self.before.tables.get("roms", {}).items()
            if key in self.after.tables.get("roms", {})
        }
        for key, row in self.before.tables.get("roms", {}).items():
            if key not in self.after.tables.get("roms", {}) and path(row) in kept:
                self.merged[key[0]] = kept[path(row)]
                if kept[path(row)] > key[0]:
                    self.problems.add("roms: merged into a newer duplicate", list(key))

    def _rehomed(self, table: str, key: Key, row: Row) -> bool:
        """Whether a merged duplicate's row lives on under the rom that stayed."""
        target = self.merged.get(row.get("rom_id"), row.get("rom_id"))
        if target not in self.merged.values():
            return False
        if table == "rom_files":
            # The rom that stayed lists the same files.
            return True
        natural = MERGEABLE.get(table)
        if natural is None:
            return False
        kept = [
            other
            for other in self.after.tables[table].values()
            if other["rom_id"] == target and all(other[c] == row[c] for c in natural)
        ]
        # One row stands in for two only if nothing the lost one held went missing.
        return any(
            all(
                _same(value, None) or value == 0 or not (_same(new, None) or new == 0)
                for column, value in row.items()
                if column in FOLDED_COLUMNS
                for new in [other.get(column)]
            )
            and (not row.get("content") or other["content"] == row["content"])
            for other in kept
        )

    def _folded(self, table: str, old: Row, name: str, new: Any) -> bool:
        """Whether a value came from the other row of the same user and merged rom."""
        if table in ("rom_notes", "collections_roms"):
            return self._merged_by_title(table, old, name, new)
        if table != "rom_user" or name not in FOLDED_COLUMNS:
            return False
        rom = self.merged.get(old["rom_id"], old["rom_id"])
        return rom in self.merged.values() and any(
            other["user_id"] == old["user_id"]
            and self.merged.get(other["rom_id"], other["rom_id"]) == rom
            and other.get(name) == new
            and (_same(old[name], None) or old[name] == 0 or old[name] < new)
            for other in self.before.tables[table].values()
        )

    def _merged_by_title(self, table: str, old: Row, name: str, new: Any) -> bool:
        """A second note of one title gets a number; a doubled entry keeps one's details."""
        rom = self.merged.get(old["rom_id"], old["rom_id"])
        twins = [
            other
            for other in self.before.tables[table].values()
            if other is not old
            and self.merged.get(other["rom_id"], other["rom_id"]) == rom
            and other["rom_id"] != old["rom_id"]
        ]
        if table == "collections_roms":
            return name in ("created_at", "updated_at") and any(
                other["collection_id"] == old["collection_id"] and other[name] == new
                for other in twins
            )
        twins = [other for other in twins if other["user_id"] == old["user_id"]]
        if name == "title":
            numbered = re.fullmatch(r"(.*) \(\d+\)", new, re.DOTALL)
            return bool(twins and numbered and numbered[1] == old["title"][:390])
        return name == "tags" and any(
            other["content"] in ("", old["content"]) and other["tags"] == new
            for other in twins
        )

    def _table(self, table: str, rows: dict[Key, Row], after: dict[Key, Row]) -> None:
        for key, old in rows.items():
            new = after.get(key)
            if new is None:
                if table == "roms" and key[0] in self.merged:
                    self.notices.add("roms: exact duplicate merged", key)
                elif table == "permission_group_grants" and (
                    old["own_only"],
                    old["action"],
                ) == (1, "delete"):
                    self.notices.add(
                        "grant of an own-only delete nobody owns removed", key
                    )
                elif not self._rehomed(table, key, old):
                    merged = old.get("rom_id") in self.merged
                    detail = " (belonged to a merged duplicate rom)" if merged else ""
                    self.problems.add(f"{table}: rows lost{detail}", list(key))
                continue
            self._columns(table, key, old, new)

    def _columns(self, table: str, key: Key, old: Row, new: Row) -> None:
        for column, value in old.items():
            name = RENAMED_COLUMNS.get((table, column), column)
            if name not in new:
                if (table, column) not in DROPPED_COLUMNS and not any(
                    value == e for e in EMPTY
                ):
                    self.problems.add(f"{table}.{column}: dropped", [*key, value])
                continue
            if _broken(value) and new[name] != value:
                # Damage an older release left, which nothing could read.
                self.notices.add(f"{table}.{name}: invalid JSON repaired", list(key))
                continue
            if _broken(new[name]) and not _broken(value):
                example = [*key, value, new[name]]
                self.problems.add(f"{table}.{name}: no longer JSON", example)
                continue
            if _same(value, new[name]):
                continue
            if name == "rom_id" and new[name] == self.merged.get(value):
                continue
            if self._folded(table, old, name, new[name]):
                continue
            rule = CHANGED_COLUMNS.get((table, name))
            if rule is None or not rule[0](old, new, value, new[name]):
                example = [*key, str(value)[:120], str(new[name])[:120]]
                self.problems.add(f"{table}.{name}: changed", example)

    # -- data that changed shape -------------------------------------------

    def _note_exists(self, rom_id: Any, user_id: Any, text: str) -> bool:
        rom_id = self.merged.get(rom_id, rom_id)
        return any(
            (note["rom_id"], note["user_id"], note["content"])
            == (rom_id, user_id, text)
            for note in self.after.tables.get("rom_notes", {}).values()
        )

    def _first_notes(self, rows: dict[Key, Row]) -> None:
        """3.2 kept notes in a table that 0021 folded into rom_user and 0057 split again."""
        for key, row in rows.items():
            if row["raw_markdown"] and not self._note_exists(
                row["rom_id"], row["user_id"], row["raw_markdown"]
            ):
                self.problems.add("rom_notes: 3.2 note lost", list(key))

    def _old_notes(self) -> None:
        """Until 0057 the only note was a rom_user column."""
        if "rom_notes" in self.before.tables:
            return
        for key, row in self.before.tables.get("rom_user", {}).items():
            text = row["note_raw_markdown"]
            if text and not self._note_exists(row["rom_id"], row["user_id"], text):
                self.problems.add(
                    "rom_user: note not carried into rom_notes", list(key)
                )

    def _members(self) -> None:
        """Until 0034 a collection listed its roms in a JSON column."""
        links = {
            (row["collection_id"], row["rom_id"])
            for row in self.after.tables.get("collections_roms", {}).values()
        }
        roms = self.before.tables.get("roms", {})
        for key, row in self.before.tables.get("collections", {}).items():
            for rom_id in row.get("roms") or []:
                # A rom deleted long ago was still listed.
                if (rom_id,) in roms and (
                    key[0],
                    self.merged.get(rom_id, rom_id),
                ) not in links:
                    self.problems.add("collections: member lost", [key[0], rom_id])

    def _rom_files(self) -> None:
        """Until 0033 a rom listed its files in a JSON column."""
        found = defaultdict(set)
        for row in self.after.tables.get("rom_files", {}).values():
            found[row["rom_id"]].add(row["file_name"])
        for key, row in self.before.tables.get("roms", {}).items():
            if key[0] in self.merged:
                continue
            for entry in row.get("files") or []:
                if isinstance(entry, str):
                    # A bare name, from before 3.5, holds no size to fill the row with.
                    self.notices.add(
                        "roms.files: bare name needs a rescan", [key[0], entry]
                    )
                elif entry["filename"] not in found[key[0]]:
                    self.problems.add(
                        "roms.files: file lost", [key[0], entry["filename"]]
                    )

    def _tracks(self) -> None:
        """Until 0094 a track's tags were a JSON column of its file."""
        tracks = self.after.tables.get("track_meta", {})
        for key, row in self.before.tables.get("rom_files", {}).items():
            meta = row.get("audio_meta")
            if not meta or key not in self.after.tables.get("rom_files", {}):
                continue
            track = tracks.get(key)
            if track is None or track["title"] != meta.get("title"):
                self.problems.add("track_meta: tags lost", list(key))

    def _groups(self) -> None:
        """0092 gave each viewer and editor the group with the same rights."""
        keys = {
            k: g.get("system_key")
            for k, g in self.after.tables.get("permission_groups", {}).items()
        }
        for key, row in self.before.tables.get("users", {}).items():
            new = self.after.tables["users"].get(key)
            wanted = {"VIEWER": "viewer", "EDITOR": "editor"}.get(row["role"])
            if new and wanted and keys.get((new["permission_group_id"],)) != wanted:
                self.problems.add("users: role lost its permission group", list(key))

    def _stored_files(self) -> None:
        for (table, key, what), digest in self.before.files.items():
            if digest is None or key not in self.after.tables.get(table, {}):
                continue
            now = self.after.files.get((table, key, what))
            if now is None:
                self.problems.add(f"{table}.{what}: points at no file any more", [*key])
            elif now != digest:
                self.problems.add(
                    f"{table}.{what}: points at another file's content", [*key]
                )
