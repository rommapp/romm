"""Which platforms take a neutral save unit."""

from collections.abc import Collection
from typing import Final

from utils.platform_slugs import UniversalPlatformSlug as UPS


class NeutralUnitRejected(ValueError):
    """A unit labelled neutral that the platform can't take."""


# Platforms with no neutral form defined yet; they sync natively.
NO_NEUTRAL_FORM: Final = frozenset({UPS.FDS, UPS.ARCADE})


def check_neutral_unit(platform_slug: str, members: Collection[str]) -> None:
    """Refuse a neutral unit on a platform with no neutral form, or one holding
    no file. Sigil names the unit's files, so their names aren't checked here.

    Args:
        members: the archive's file entries, or the raw part's file name for a
            `SINGLE` unit.

    Raises:
        NeutralUnitRejected: with the reason a client can show.
    """
    if platform_slug in NO_NEUTRAL_FORM:
        raise NeutralUnitRejected(
            f"{platform_slug} has no neutral form yet; push it as native"
        )
    if not members:
        raise NeutralUnitRejected("the unit holds no save")
