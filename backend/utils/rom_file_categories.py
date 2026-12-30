from models.rom import RomFileCategory
from utils.rom_patcher import is_patch_file_name


def effective_category(
    file_name: str, category: RomFileCategory | None
) -> RomFileCategory:
    """The category a file is shown and filtered under, given its stored one."""
    # Rows scanned before patch formats were classified still carry their folder's.
    if is_patch_file_name(file_name):
        return RomFileCategory.PATCH
    # A file outside any category folder has no category, and is the game's own.
    return category or RomFileCategory.GAME
