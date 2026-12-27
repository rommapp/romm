from typing import Annotated, Any, TypedDict

from fastapi import HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, status
from pydantic import StringConstraints

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from endpoints.responses.rom import UserNoteSchema
from handler.auth.constants import Scope
from handler.auth.dependencies import visible_rom_or_404
from handler.database import db_rom_handler
from models.rom import ROM_NOTE_TITLE_MAX_LENGTH
from utils.router import APIRouter, RomIdPath
from utils.validation import QueryValues, ValueList

router = APIRouter()

DEFAULT_PUBLIC_ONLY = Query(False, description="Only return public notes")
DEFAULT_SEARCH = Query(None, description="Search notes by title or content")
NOTE_TITLE_409 = "The caller already has a note with this title on the rom."

NoteTitle = Annotated[str, StringConstraints(max_length=ROM_NOTE_TITLE_MAX_LENGTH)]


class RomNoteCreatePayload(BaseModel):
    title: NoteTitle
    content: str = ""
    is_public: bool = False
    tags: ValueList[str] | None = None


class RomNoteUpdatePayload(TypedDict, total=False):
    title: NoteTitle
    content: str
    is_public: bool
    tags: ValueList[str] | None


@protected_route(
    router.get,
    "/{id}/notes",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def get_rom_notes(
    request: Request,
    id: RomIdPath,
    public_only: bool = DEFAULT_PUBLIC_ONLY,
    search: str = DEFAULT_SEARCH,
    tags: Annotated[QueryValues[str], Query(description="Filter by tags")] = None,
) -> list[UserNoteSchema]:
    """Get all notes for a ROM."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    if tags is None:
        tags = []

    notes = db_rom_handler.get_rom_notes(
        rom_id=id,
        user_id=request.user.id,
        public_only=public_only,
        search=search,
        tags=tags,
    )

    return [UserNoteSchema.from_rom_note(note) for note in notes]


@protected_route(
    router.get,
    "/{id}/notes/identifiers",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def get_rom_note_identifiers(
    request: Request,
    id: RomIdPath,
) -> list[int]:
    """Get all note identifiers for a ROM."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    return db_rom_handler.get_rom_note_ids(
        rom_id=id,
        user_id=request.user.id,
    )


@protected_route(
    router.post,
    "/{id}/notes",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_409_CONFLICT: {"description": NOTE_TITLE_409},
    },
)
async def create_rom_note(
    request: Request,
    id: RomIdPath,
    note_data: RomNoteCreatePayload,
) -> UserNoteSchema:
    """Create a new note for a ROM."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    # route-errors: raises 409
    note = db_rom_handler.create_rom_note(
        rom_id=id,
        user_id=request.user.id,
        **note_data.model_dump(),
    )

    # Add author identity to the note data
    note["username"] = request.user.username
    note["user_avatar_path"] = request.user.avatar_path
    note["user_updated_at"] = request.user.updated_at
    return UserNoteSchema.model_validate(note)


@protected_route(
    router.put,
    "/{id}/notes/{note_id}",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the caller has no note with this note ID on the rom."
        },
        status.HTTP_409_CONFLICT: {"description": NOTE_TITLE_409},
    },
)
async def update_rom_note(
    request: Request,
    id: RomIdPath,
    note_id: Annotated[int, PathVar(description="Note id.", ge=1)],
    note_data: RomNoteUpdatePayload,
) -> UserNoteSchema:
    """Update a ROM note."""
    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    # route-errors: raises 409
    note = db_rom_handler.update_rom_note(
        note_id=note_id,
        user_id=request.user.id,
        rom_id=rom.id,
        **note_data,
    )

    if not note:
        raise HTTPException(
            status_code=404, detail="Note not found or not owned by user"
        )

    # Add author identity to the note data
    note["username"] = request.user.username
    note["user_avatar_path"] = request.user.avatar_path
    note["user_updated_at"] = request.user.updated_at
    return UserNoteSchema.model_validate(note)


@protected_route(
    router.delete,
    "/{id}/notes/{note_id}",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the caller has no note with this note ID on the rom."
        },
    },
)
async def delete_rom_note(
    request: Request,
    id: RomIdPath,
    note_id: Annotated[int, PathVar(description="Note id.", ge=1)],
) -> dict[str, Any]:
    """Delete a ROM note."""
    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    success = db_rom_handler.delete_rom_note(
        note_id=note_id, user_id=request.user.id, rom_id=rom.id
    )

    if not success:
        raise HTTPException(
            status_code=404, detail="Note not found or not owned by user"
        )

    return {"message": "Note deleted successfully"}
