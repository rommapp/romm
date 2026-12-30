from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import (
    SQLColumnExpression,
    String,
    and_,
    cast,
    delete,
    false,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement, UnaryExpression
from sqlalchemy.sql.selectable import Select

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database.base_handler import DBBaseHandler, affected_rows
from models.music import MusicFavoriteTrack, MusicPlaylist, MusicPlaylistTrack
from models.platform import Platform
from models.rom import Rom, RomFile, RomMetadata, TrackMeta
from utils.sql_dialect import json_array_contains_value, nulls_last


def _insert_free(
    session: Session,
    model: type[MusicPlaylistTrack | MusicFavoriteTrack],
    rows: list[dict[str, Any]],
) -> int:
    """Insert `rows`, skipping any a concurrent request added first, and return how many went in."""
    try:
        with session.begin_nested():
            session.execute(insert(model), rows)
        return len(rows)
    except IntegrityError:
        pass
    added = 0
    for row in rows:
        try:
            with session.begin_nested():
                session.execute(insert(model), [row])
        except IntegrityError:
            continue
        added += 1
    return added


def _track_text_match(search: str) -> ColumnElement[bool]:
    return or_(
        TrackMeta.title.icontains(search, autoescape=True),
        TrackMeta.artist.icontains(search, autoescape=True),
        TrackMeta.album.icontains(search, autoescape=True),
        # Untagged tracks, chiptunes among them, are named by file.
        RomFile.file_name.icontains(search, autoescape=True),
    )


class DBMusicHandler(DBBaseHandler):
    @begin_session
    def add_playlist(
        self,
        playlist: MusicPlaylist,
        session: Session = INJECTED_SESSION,
    ) -> MusicPlaylist:
        playlist = session.merge(playlist)
        session.flush()

        return session.scalars(
            select(MusicPlaylist).filter_by(id=playlist.id).limit(1)
        ).one()

    @begin_session
    def get_playlist(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> MusicPlaylist | None:
        return session.scalar(select(MusicPlaylist).filter_by(id=id).limit(1))

    @begin_session
    def get_playlist_by_name(
        self,
        name: str,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> MusicPlaylist | None:
        return session.scalar(
            select(MusicPlaylist).filter_by(name=name, user_id=user_id).limit(1)
        )

    @begin_session
    def get_playlists(
        self,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[MusicPlaylist]:
        """The user's own playlists plus other users' public ones."""
        return (
            session.scalars(
                select(MusicPlaylist)
                .where(
                    or_(
                        MusicPlaylist.user_id == user_id,
                        MusicPlaylist.is_public.is_(True),
                    )
                )
                .order_by(MusicPlaylist.name.asc())
            )
            .unique()
            .all()
        )

    @begin_session
    def update_playlist(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> MusicPlaylist:
        session.execute(
            update(MusicPlaylist)
            .where(MusicPlaylist.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )

        return session.scalars(select(MusicPlaylist).filter_by(id=id).limit(1)).one()

    @begin_session
    def delete_playlist(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        session.execute(
            delete(MusicPlaylist)
            .where(MusicPlaylist.id == id)
            .execution_options(synchronize_session="evaluate")
        )

    @begin_session
    def get_playlist_track_counts(
        self,
        playlist_ids: Sequence[int],
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> dict[int, int]:
        """Entry counts per playlist, of the tracks on ROMs `visibility` shows."""
        if not playlist_ids:
            return {}
        query = select(MusicPlaylistTrack.playlist_id, func.count()).where(
            MusicPlaylistTrack.playlist_id.in_(playlist_ids)
        )
        if not visibility.is_unrestricted:
            query = visibility.restrict(
                query.join(RomFile, RomFile.id == MusicPlaylistTrack.rom_file_id),
                RomFile.rom_id,
            )
        rows = session.execute(query.group_by(MusicPlaylistTrack.playlist_id)).all()
        return {playlist_id: count for playlist_id, count in rows}

    @begin_session
    def get_playlist_entries(
        self,
        playlist_id: int,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[MusicPlaylistTrack]:
        return session.scalars(
            select(MusicPlaylistTrack)
            .filter_by(playlist_id=playlist_id)
            .order_by(MusicPlaylistTrack.position.asc(), MusicPlaylistTrack.id.asc())
        ).all()

    @begin_session
    def add_tracks_to_playlist(
        self,
        playlist_id: int,
        rom_file_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> int:
        candidates = list(dict.fromkeys(rom_file_ids))
        if not candidates:
            return 0
        existing = set(
            session.scalars(
                select(MusicPlaylistTrack.rom_file_id).where(
                    MusicPlaylistTrack.playlist_id == playlist_id,
                    MusicPlaylistTrack.rom_file_id.in_(candidates),
                )
            ).all()
        )
        new_entries = [e for e in candidates if e not in existing]
        if not new_entries:
            return 0

        next_position = (
            session.scalar(
                select(func.max(MusicPlaylistTrack.position)).where(
                    MusicPlaylistTrack.playlist_id == playlist_id
                )
            )
            or 0
        ) + 1
        added = _insert_free(
            session,
            MusicPlaylistTrack,
            [
                {
                    "playlist_id": playlist_id,
                    "rom_file_id": rom_file_id,
                    "position": next_position + offset,
                }
                for offset, rom_file_id in enumerate(new_entries)
            ],
        )
        if added:
            self._touch(playlist_id, session)
        return added

    @begin_session
    def remove_tracks_from_playlist(
        self,
        playlist_id: int,
        rom_file_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> int:
        if not rom_file_ids:
            return 0
        result = session.execute(
            delete(MusicPlaylistTrack).where(
                MusicPlaylistTrack.playlist_id == playlist_id,
                MusicPlaylistTrack.rom_file_id.in_(rom_file_ids),
            )
        )
        if affected_rows(result) > 0:
            self._touch(playlist_id, session)
        return affected_rows(result)

    @begin_session
    def set_playlist_track_order(
        self,
        playlist_id: int,
        ordered_entry_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Rewrite positions to match ordered_entry_ids; entries not listed keep
        their relative order after the listed ones."""
        entries = session.scalars(
            select(MusicPlaylistTrack)
            .filter_by(playlist_id=playlist_id)
            .order_by(MusicPlaylistTrack.position.asc(), MusicPlaylistTrack.id.asc())
        ).all()
        by_id = {e.id: e for e in entries}
        ordered_ids = set(ordered_entry_ids)
        ordered = [by_id[eid] for eid in ordered_entry_ids if eid in by_id]
        remaining = [e for e in entries if e.id not in ordered_ids]
        for position, entry in enumerate(ordered + remaining):
            entry.position = position
        session.flush()
        self._touch(playlist_id, session)

    @begin_session
    def add_favorite_tracks(
        self,
        user_id: int,
        rom_file_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> int:
        candidates = list(dict.fromkeys(rom_file_ids))
        if not candidates:
            return 0
        existing = set(
            session.scalars(
                select(MusicFavoriteTrack.rom_file_id).where(
                    MusicFavoriteTrack.user_id == user_id,
                    MusicFavoriteTrack.rom_file_id.in_(candidates),
                )
            ).all()
        )
        new_entries = [e for e in candidates if e not in existing]
        if not new_entries:
            return 0
        return _insert_free(
            session,
            MusicFavoriteTrack,
            [
                {"user_id": user_id, "rom_file_id": rom_file_id}
                for rom_file_id in new_entries
            ],
        )

    @begin_session
    def remove_favorite_tracks(
        self,
        user_id: int,
        rom_file_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> int:
        if not rom_file_ids:
            return 0
        result = session.execute(
            delete(MusicFavoriteTrack).where(
                MusicFavoriteTrack.user_id == user_id,
                MusicFavoriteTrack.rom_file_id.in_(rom_file_ids),
            )
        )
        return affected_rows(result)

    @staticmethod
    def _touch(playlist_id: int, session: Session) -> None:
        session.execute(
            update(MusicPlaylist)
            .where(MusicPlaylist.id == playlist_id)
            .values(updated_at=datetime.now(timezone.utc))
            .execution_options(synchronize_session="evaluate")
        )

    def _music_where(
        self,
        *,
        visibility: RomVisibilityFilter,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        rom_id: int | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        exclude_field: str | None = None,
    ) -> list[Any]:
        clauses: list[Any] = visibility.clauses()
        if rom_id is not None:
            clauses.append(Rom.id == rom_id)
        if search:
            clauses.append(_track_text_match(search))
        if artist and exclude_field != "artist":
            clauses.append(func.lower(TrackMeta.artist) == artist.lower())
        if album and exclude_field != "album":
            clauses.append(func.lower(TrackMeta.album) == album.lower())
        if genre and exclude_field != "genre":
            clauses.append(func.lower(TrackMeta.genre) == genre.lower())
        if platform_ids:
            clauses.append(Rom.platform_id.in_(platform_ids))
        if game_genre and exclude_field != "game_genre":
            clauses.append(json_array_contains_value(RomMetadata.genres, game_genre))
        if year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year == year)
        if min_year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year >= min_year)
        if max_year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year <= max_year)
        if min_duration is not None:
            clauses.append(TrackMeta.duration_seconds >= min_duration)
        if max_duration is not None:
            clauses.append(TrackMeta.duration_seconds <= max_duration)
        return clauses

    @begin_session
    def get_music_tracks(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        rom_id: int | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "title",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        is_favorite_user_id: int | None = None,
        only_favorites: bool = False,
        playlist_id: int | None = None,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        if only_favorites and is_favorite_user_id is None:
            return [], 0
        where = self._music_where(
            visibility=visibility,
            search=search,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            platform_ids=platform_ids,
            rom_id=rom_id,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        is_favorite_col = (
            MusicFavoriteTrack.user_id.is_not(None)
            if is_favorite_user_id is not None
            else false()
        )
        base = (
            select(
                TrackMeta.rom_file_id,
                TrackMeta.rom_id,
                TrackMeta.title,
                TrackMeta.artist,
                TrackMeta.album,
                TrackMeta.genre,
                TrackMeta.year,
                TrackMeta.track,
                TrackMeta.disc,
                TrackMeta.duration_seconds,
                TrackMeta.has_embedded_cover,
                TrackMeta.cover_path,
                RomFile.file_name.label("file_name"),
                is_favorite_col.label("is_favorite"),
                Rom.name.label("game_name"),
                Rom.path_cover_l.label("path_cover_l"),
                RomMetadata.genres.label("game_genres"),
                RomFile.created_at.label("added_at"),
                Platform.id.label("platform_id"),
                Platform.slug.label("platform_slug"),
                Platform.name.label("platform_name"),
            )
            .select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .outerjoin(RomMetadata, RomMetadata.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
        )
        if is_favorite_user_id is not None:
            favorite_on = and_(
                MusicFavoriteTrack.user_id == is_favorite_user_id,
                MusicFavoriteTrack.rom_file_id == TrackMeta.rom_file_id,
            )
            base = (
                base.join(MusicFavoriteTrack, favorite_on)
                if only_favorites
                else base.outerjoin(MusicFavoriteTrack, favorite_on)
            )
        if playlist_id is not None:
            base = base.join(
                MusicPlaylistTrack,
                and_(
                    MusicPlaylistTrack.playlist_id == playlist_id,
                    MusicPlaylistTrack.rom_file_id == TrackMeta.rom_file_id,
                ),
            )
        base = base.where(*where)
        # Count over a single-column projection: the full select carries a JSON
        # genres blob that would otherwise be materialized just to be counted.
        count_subquery = base.with_only_columns(TrackMeta.rom_file_id).subquery()
        total = session.scalar(select(func.count()).select_from(count_subquery)) or 0
        order_map: dict[str, SQLColumnExpression[Any]] = {
            # Untagged tracks, chiptunes among them, are shown by file name.
            "title": func.coalesce(TrackMeta.title, RomFile.file_name),
            "artist": TrackMeta.artist,
            "album": TrackMeta.album,
            "year": TrackMeta.year,
            "duration": TrackMeta.duration_seconds,
            "platform": Platform.name,
            "added": RomFile.created_at,
        }
        if playlist_id is not None:
            order_map["position"] = MusicPlaylistTrack.position
        col = order_map.get(order_by, order_map["title"])
        rows = session.execute(
            base.order_by(nulls_last(col, order_dir == "desc"), TrackMeta.rom_file_id)
            .limit(limit)
            .offset(offset)
        ).all()
        return rows, total

    @begin_session
    def get_music_facet(
        self,
        *,
        field: str,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "count",
        order_dir: str = "desc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        facet_columns = {
            "artists": (TrackMeta.artist, "artist"),
            "albums": (TrackMeta.album, "album"),
            "genres": (TrackMeta.genre, "genre"),
            "years": (TrackMeta.year, "year"),
        }
        col, own = facet_columns[field]
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            platform_ids=platform_ids,
            year=year,
            min_duration=min_duration,
            max_duration=max_duration,
            exclude_field=own,
        )
        where.append(col.is_not(None))
        if field != "years":
            where.append(func.length(func.trim(col)) > 0)
        if search:
            target = cast(col, String) if field == "years" else col
            where.append(target.icontains(search, autoescape=True))
        count_col = func.count().label("count")
        base = (
            select(col.label("value"), count_col)
            .select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
            .where(*where)
            .group_by(col)
        )
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "value":
            primary = col.asc() if order_dir != "desc" else col.desc()
        else:
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        rows = session.execute(
            base.order_by(primary, col.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total

    def _music_facet_joins[S: Select[*tuple[Any, ...]]](self, statement: S) -> S:
        return (
            statement.select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .outerjoin(RomMetadata, RomMetadata.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
        )

    @begin_session
    def get_music_stats(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> tuple[int, float]:
        """Total track count and total duration, for the jukebox home cards.

        A count and a SUM beat shipping the catalog to the client just to
        derive two numbers from it.
        """
        where = self._music_where(
            visibility=visibility,
        )
        row = session.execute(
            self._music_facet_joins(
                select(
                    func.count().label("total"),
                    func.coalesce(func.sum(TrackMeta.duration_seconds), 0.0).label(
                        "duration"
                    ),
                )
            ).where(*where)
        ).one()
        return int(row.total or 0), float(row.duration or 0.0)

    @begin_session
    def get_music_game_genre_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "count",
        order_dir: str = "desc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Distinct *game* genres over the tracked roms, with track counts.

        `RomMetadata.genres` is a JSON array, so it can't be grouped in SQL the
        way the scalar tag facets are. Counting per rom first keeps the rows
        proportional to games rather than tracks, then the arrays are folded in
        Python -- the same shape `_collect_filter_values` uses for ROM filters.
        """
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            platform_ids=platform_ids,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        per_rom = self._music_facet_joins(
            select(Rom.id.label("rom_id"), func.count().label("total"))
        ).where(*where)
        counts_by_rom = {
            row.rom_id: row.total
            for row in session.execute(per_rom.group_by(Rom.id)).all()
        }
        if not counts_by_rom:
            return [], 0

        totals: Counter[str] = Counter()
        genre_rows = session.execute(
            select(RomMetadata.rom_id, RomMetadata.genres).where(
                RomMetadata.rom_id.in_(counts_by_rom.keys())
            )
        ).all()
        needle = search.lower() if search else None
        for rom_id, genres in genre_rows:
            for value in genres or []:
                name = (value or "").strip()
                if not name:
                    continue
                if needle and needle not in name.lower():
                    continue
                totals[name] += counts_by_rom[rom_id]

        items = list(totals.items())
        if order_by == "value":
            items.sort(key=lambda kv: kv[0].lower(), reverse=order_dir == "desc")
        else:
            items.sort(key=lambda kv: (-kv[1], kv[0].lower()))
            if order_dir == "asc":
                items.reverse()
        rows = [
            SimpleNamespace(value=name, count=count)
            for name, count in items[offset : offset + limit]
        ]
        return rows, len(items)

    @begin_session
    def get_music_platform_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "value",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Platforms that have soundtrack tracks, with per-platform counts."""
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        if search:
            where.append(Platform.name.icontains(search, autoescape=True))
        count_col = func.count().label("count")
        base = self._music_facet_joins(
            select(
                Platform.id.label("id"),
                Platform.slug.label("slug"),
                Platform.fs_slug.label("fs_slug"),
                Platform.name.label("name"),
                count_col,
            )
        ).where(*where)
        base = base.group_by(
            Platform.id, Platform.slug, Platform.fs_slug, Platform.name
        )
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "count":
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        else:
            primary = (
                Platform.name.desc() if order_dir == "desc" else Platform.name.asc()
            )
        rows = session.execute(
            base.order_by(primary, Platform.name.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total

    @begin_session
    def get_music_game_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "value",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Games that have soundtrack tracks -- the jukebox's album list."""
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            platform_ids=platform_ids,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        if search:
            where.append(
                or_(
                    Rom.name.icontains(search, autoescape=True),
                    _track_text_match(search),
                )
            )
        count_col = func.count().label("count")
        base = self._music_facet_joins(
            select(
                Rom.id.label("rom_id"),
                Rom.name.label("name"),
                Rom.path_cover_l.label("path_cover_l"),
                Platform.id.label("platform_id"),
                Platform.slug.label("platform_slug"),
                Platform.name.label("platform_name"),
                count_col,
            )
        ).where(*where)
        base = base.group_by(
            Rom.id,
            Rom.name,
            Rom.path_cover_l,
            Platform.id,
            Platform.slug,
            Platform.name,
        )
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "count":
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        else:
            primary = Rom.name.desc() if order_dir == "desc" else Rom.name.asc()
        rows = session.execute(
            base.order_by(primary, Rom.name.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total


db_music_handler = DBMusicHandler()
