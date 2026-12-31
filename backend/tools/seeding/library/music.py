import random
from typing import Any

from sqlalchemy import Connection, select
from tools.seeding.chance import Ids
from tools.seeding.database import Insert, next_id, table
from tools.seeding.library.audio import SECONDS
from tools.seeding.library.rom_files import file_row
from tools.seeding.library.roms import Game
from tools.seeding.library.tunes import SOUNDS, track_audio

from models.rom import RomFileCategory

TRACK_TITLES = [
    "Title Screen",
    "Opening",
    "Main Theme",
    "Overworld",
    "Field",
    "Town",
    "Cave",
    "Underwater",
    "Battle",
    "Boss Battle",
    "Final Boss",
    "Victory",
    "Game Over",
    "Shop",
    "Character Select",
    "Stage 1",
    "Stage 2",
    "Stage 3",
    "Credits",
    "Ending",
]

# Fabricated, so no real person is attributed to fake data.
COMPOSERS = [
    "A. Brightwater",
    "H. Vance",
    "K. Solberg",
    "M. Ferreira",
    "N. Okabe",
    "R. Lindqvist",
    "S. Delacroix",
    "T. Mbeki",
    "V. Antonov",
    "Y. Castellanos",
]

TRACK_GENRES = [
    "Chiptune",
    "Orchestral",
    "Ambient",
    "Rock",
    "Jazz",
    "Electronic",
    "Synthwave",
]


def soundtrack(
    rng: random.Random, ids: Ids, game: Game, max_tracks: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    album = f"{game.facts['title']} Original Soundtrack"
    composer = rng.choice(COMPOSERS)
    genre = rng.choice(TRACK_GENRES)
    year = game.facts.get("year")
    n_tracks = rng.randint(3, max(3, max_tracks))
    files, tracks = [], []
    for number, title in enumerate(
        rng.sample(TRACK_TITLES, k=min(n_tracks, len(TRACK_TITLES))),
        start=1,
    ):
        row = file_row(
            ids,
            game,
            RomFileCategory.SOUNDTRACK,
            f"{number:02d} - {title}.wav",
            len(track_audio(number)),
        )
        files.append(row)
        tracks.append(
            {
                "rom_file_id": row["id"],
                "rom_id": game.id,
                "title": title,
                "artist": composer,
                "album": album,
                "genre": genre,
                "year": year,
                "track": number,
                "disc": 1,
                "duration_seconds": SECONDS,
                "has_embedded_cover": rng.random() < 0.3,
                "cover_path": None,
                "created_at": game.created,
                "updated_at": game.created,
            }
        )
    return files, tracks


def favorite_tracks(conn: Connection) -> list[int]:
    meta = table("track_meta")
    favored: list[int] = []
    games: list[int] = []
    for number in range(1, SOUNDS + 1):
        row = conn.execute(
            select(meta.c.rom_file_id, meta.c.rom_id)
            .where(meta.c.track == number, meta.c.rom_id.not_in(games))
            .order_by(meta.c.rom_file_id)
            .limit(1)
        ).first()
        if row:
            favored.append(row.rom_file_id)
            games.append(row.rom_id)
    return favored


def playlists_and_favorites(conn: Connection, insert: Insert, users: list[int]) -> None:
    files = table("rom_files")
    tracks = list(
        conn.scalars(
            select(files.c.id)
            .where(files.c.category == RomFileCategory.SOUNDTRACK)
            .order_by(files.c.id)
            .limit(60)
        ).all()
    )
    favored = favorite_tracks(conn)
    playlist_id = next_id(conn, "music_playlists")
    playlists, entries, favorites = [], [], []
    for index, user_id in enumerate(users):
        playlists.append(
            {
                "id": playlist_id,
                "user_id": user_id,
                "name": f"SEED playlist {playlist_id}",
                "description": "Seeded playlist",
                "is_public": index % 2 == 0,
            }
        )
        entries += [
            {"playlist_id": playlist_id, "rom_file_id": track, "position": position}
            for position, track in enumerate(tracks[:10])
        ]
        favorites += [{"user_id": user_id, "rom_file_id": t} for t in favored]
        playlist_id += 1
    insert(conn, table("music_playlists"), playlists)
    insert(conn, table("music_playlist_tracks"), entries)
    insert(conn, table("music_favorite_tracks"), favorites)
