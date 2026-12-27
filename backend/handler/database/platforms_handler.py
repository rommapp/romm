import functools
from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Select, delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from models.platform import Platform
from models.rom import Rom

from .base_handler import DBBaseHandler
from .roms_handler import FILTER_VALUES_BUMP_KEY

# Default for a `query` parameter that with_firmware fills before the body runs.
INJECTED_PLATFORM_QUERY = cast(Select[Platform], None)


def with_firmware[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        kwargs["query"] = select(Platform).options(
            selectinload(Platform.firmware),
        )
        return func(*args, **kwargs)

    return wrapper


def _with_visible_totals(
    session: Session,
    query: Select[Platform],
    visibility: RomVisibilityFilter,
    platform_id: int | None = None,
) -> list[Platform]:
    """Load `query`'s platforms, their totals counting only the ROMs `visibility` shows.

    Args:
        platform_id: The one platform `query` selects. MariaDB doesn't push the outer
            WHERE into the grouped derived table, so it narrows the hidden totals itself.
    """
    # The totals are adjusted in place, so a shared session must not reuse an adjusted row.
    query = query.execution_options(populate_existing=True)
    # Callers drop hidden platforms, so only the ROMs hidden on the rest count.
    hidden = visibility.hidden_on_visible_platforms_clause()
    if hidden is None:
        return list(session.scalars(query).unique().all())

    hidden_roms = select(
        Rom.platform_id,
        func.count(Rom.id).label("rom_count"),
        func.coalesce(func.sum(Rom.fs_size_bytes), 0).label("fs_size_bytes"),
    ).where(hidden)
    if platform_id is not None:
        hidden_roms = hidden_roms.where(Rom.platform_id == platform_id)
    totals = hidden_roms.group_by(Rom.platform_id).subquery()
    # One statement, so the hidden totals never exceed the full totals it computes.
    rows = (
        session.execute(
            query.add_columns(totals.c.rom_count, totals.c.fs_size_bytes).outerjoin(
                totals, totals.c.platform_id == Platform.id
            )
        )
        .unique()
        .all()
    )
    platforms = []
    for platform, hidden_count, hidden_size in rows:
        if hidden_count:
            set_committed_value(
                platform, "rom_count", platform.rom_count - hidden_count
            )
            set_committed_value(
                platform, "fs_size_bytes", platform.fs_size_bytes - int(hidden_size)
            )
        platforms.append(platform)
    return platforms


class DBPlatformsHandler(DBBaseHandler):
    @begin_session
    @with_firmware
    def add_platform(
        self,
        platform: Platform,
        query: Select[Platform] = INJECTED_PLATFORM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Platform:
        platform = session.merge(platform)
        session.flush()

        return session.scalars(query.filter_by(id=platform.id).limit(1)).one()

    @begin_session
    def update_platform(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> Platform:
        session.execute(
            update(Platform)
            .where(Platform.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )
        return session.scalars(select(Platform).filter_by(id=id)).one()

    @begin_session
    @with_firmware
    def get_platform(
        self,
        id: int,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        query: Select[Platform] = INJECTED_PLATFORM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Platform | None:
        platforms = _with_visible_totals(
            session, query.filter_by(id=id).limit(1), visibility, platform_id=id
        )
        return platforms[0] if platforms else None

    @begin_session
    @with_firmware
    def get_platforms(
        self,
        updated_after: datetime | None = None,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        query: Select[Platform] = INJECTED_PLATFORM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Platform]:
        """The platforms `visibility` shows, their totals counting only its ROMs."""
        if updated_after:
            query = query.filter(Platform.updated_at > updated_after)
        if visibility.hidden_platform_ids:
            query = query.filter(Platform.id.not_in(visibility.hidden_platform_ids))

        return _with_visible_totals(
            session, query.order_by(Platform.name.asc()), visibility
        )

    @begin_session
    def get_platform_ids(
        self,
        hidden_platform_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[int]:
        """Ids only, deliberately off `with_firmware`: its eager load fires anyway."""
        query = select(Platform).order_by(Platform.name.asc())

        if hidden_platform_ids:
            query = query.filter(Platform.id.not_in(hidden_platform_ids))

        return list(session.scalars(query.with_only_columns(Platform.id)).all())

    @begin_session
    def get_fs_slugs_by_id(self, session: Session = INJECTED_SESSION) -> dict[int, str]:
        """Every platform's folder name, keyed by platform id."""
        rows = session.execute(select(Platform.id, Platform.fs_slug)).all()
        return {row.id: row.fs_slug for row in rows}

    @begin_session
    @with_firmware
    def get_platform_by_fs_slug(
        self,
        fs_slug: str,
        query: Select[Platform] = INJECTED_PLATFORM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Platform | None:
        # Two rows can share a folder, so the order keeps the answer stable.
        query = query.order_by(Platform.id)
        platform = session.scalar(query.filter_by(fs_slug=fs_slug).limit(1))
        if platform:
            return platform

        # Folder names are matched case-insensitively everywhere else, so a
        # folder renamed only in case is the same platform, not a new one.
        return session.scalar(
            query.filter(func.lower(Platform.fs_slug) == fs_slug.lower()).limit(1)
        )

    @begin_session
    @with_firmware
    def get_platform_by_slug(
        self,
        slug: str,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        query: Select[Platform] = INJECTED_PLATFORM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Platform | None:
        """A platform with `slug` that `visibility` doesn't hide."""
        query = query.filter_by(slug=slug)
        if visibility.hidden_platform_ids:
            query = query.filter(Platform.id.not_in(visibility.hidden_platform_ids))
        return session.scalar(query.limit(1))

    @begin_session
    def delete_platform(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        # Remove all roms from that platforms first
        session.execute(
            delete(Rom)
            .where(Rom.platform_id == id)
            .execution_options(synchronize_session="evaluate")
        )

        session.execute(
            delete(Platform)
            .where(Platform.id == id)
            .execution_options(synchronize_session="evaluate")
        )
        session.info[FILTER_VALUES_BUMP_KEY] = True

    @begin_session
    def mark_missing_platforms(
        self,
        fs_platforms_to_keep: list[str],
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Platform]:
        """Flag every platform without a folder, and its ROMs, as missing."""
        missing_platforms = (
            session.scalars(
                select(Platform)
                .order_by(Platform.name.asc())
                .where(
                    or_(
                        Platform.fs_slug.not_in(fs_platforms_to_keep),
                        Platform.slug.is_(None),
                    )
                )
            )
            .unique()
            .all()
        )
        if not missing_platforms:
            return missing_platforms

        ids = [platform.id for platform in missing_platforms]
        # Skipping flagged rows keeps `updated_at` usable as an incremental signal.
        session.execute(
            update(Platform)
            .where(Platform.id.in_(ids), Platform.missing_from_fs.is_(False))
            .values(missing_from_fs=True)
            # The returned platforms carry the new flag.
            .execution_options(synchronize_session="evaluate")
        )
        session.execute(
            update(Rom)
            .where(Rom.platform_id.in_(ids), Rom.missing_from_fs.is_(False))
            .values(missing_from_fs=True)
            .execution_options(synchronize_session=False)
        )
        return missing_platforms
