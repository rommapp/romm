from sqlalchemy.exc import DontWrapMixin


class RomFileOwnerChangedError(Exception):
    def __init__(self, rom_file_id: int) -> None:
        self.message = (
            f"Rom file {rom_file_id} moved to another rom while it was being locked"
        )
        super().__init__(self.message)

    def __repr__(self) -> str:
        return self.message


class LastAdminError(Exception):
    def __init__(self, user_id: int) -> None:
        self.message = f"User {user_id} is the last enabled admin"
        super().__init__(self.message)

    def __repr__(self) -> str:
        return self.message


class UnstorableValueError(DontWrapMixin, ValueError):
    """A statement carries a value no supported database driver can send."""

    def __init__(self) -> None:
        super().__init__("A value can't be stored in the database")
