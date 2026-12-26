import asyncio
import contextlib
import os
import re
from typing import Annotated, Any
from urllib.parse import unquote

from fastapi import Body, Header, HTTPException
from fastapi import Path as PathVar
from fastapi import Request, status
from fastapi.responses import Response

from decorators.auth import protected_route
from endpoints.responses.rom import AddedWalkthroughSchema
from endpoints.roms.upload import ROM_FILE_UPLOAD_RESPONSES, receive_rom_file
from exceptions.fs_exceptions import (
    RomAlreadyExistsException,
    RomListedByPlaylistException,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import visible_rom_or_404
from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from handler.roms.conversion import assert_promotable, promote_single_file_to_folder
from handler.roms.upload import CATEGORY_UPLOAD_FOLDERS
from handler.walkthrough import fetch_gamefaqs_guide, validate_gamefaqs_url
from handler.walkthrough.gamefaqs import GameFAQsFetchError
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.rom import DocSource, RomFile, RomFileCategory
from utils.router import APIRouter, RomIdPath

router = APIRouter()

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str, fallback: str = "walkthrough") -> str:
    slug = _SLUG_RE.sub("-", value.lower()).strip("-")
    return (slug[:80] or fallback).strip("-") or fallback


def _decode_header(value: str | None) -> str | None:
    """Percent-decode an optional header value, trimming to the DB column max."""
    if not value:
        return None
    decoded = unquote(value).strip()
    return decoded[:512] or None


@protected_route(
    router.post,
    "/{id}/walkthroughs/files",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        **ROM_FILE_UPLOAD_RESPONSES,
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def add_rom_walkthrough_file(
    request: Request,
    id: RomIdPath,
    filename: Annotated[
        str,
        Header(
            description="The name of the file being uploaded.",
            alias="x-upload-filename",
        ),
    ],
    author: Annotated[
        str | None,
        Header(description="Optional walkthrough author.", alias="x-doc-author"),
    ] = None,
    title: Annotated[
        str | None,
        Header(description="Optional walkthrough title.", alias="x-doc-title"),
    ] = None,
) -> Response:
    """Upload a walkthrough document into the ROM's own walkthrough/ subfolder."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    rom_file = await receive_rom_file(
        request, rom, CATEGORY_UPLOAD_FOLDERS[RomFileCategory.WALKTHROUGH], filename
    )
    if rom_file:
        db_rom_handler.upsert_doc_meta(
            rom_file_id=rom_file.id,
            values={
                "author": _decode_header(author),
                "title": _decode_header(title),
            },
        )

    return Response(status_code=status.HTTP_201_CREATED)


@protected_route(
    router.post,
    "/{id}/walkthroughs/gamefaqs",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The URL is not an https GameFAQs URL, or the rom's single file cannot"
                " move into a folder because a playlist lists it."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_409_CONFLICT: {
            "description": "The rom's single file cannot move into a folder of its own because one with that name exists."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The walkthrough could not be saved."
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": (
                "No guide could be fetched from GameFAQs or, if GameFAQs blocked the"
                " request, from the Wayback Machine."
            )
        },
    },
)
async def add_rom_gamefaqs_walkthrough(
    request: Request,
    id: RomIdPath,
    body: Annotated[dict[str, Any], Body()],
) -> AddedWalkthroughSchema:
    """Fetch a GameFAQs text guide by URL and store it as a walkthrough.

    When GameFAQs blocks the request, the guide's latest Wayback Machine snapshot
    is stored instead. The page is reduced to plain text; no HTML is persisted.
    """

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    url = (body.get("url") or "").strip()
    try:
        validate_gamefaqs_url(url)
        # Checked before the remote fetch, though promotion checks it again.
        await asyncio.to_thread(assert_promotable, rom)
    except (ValueError, RomListedByPlaylistException) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    try:
        guide = await fetch_gamefaqs_guide(url)
    except GameFAQsFetchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc

    if rom.has_simple_single_file:
        try:
            rom = await promote_single_file_to_folder(rom)
        except RomListedByPlaylistException as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        except RomAlreadyExistsException as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc

    walkthrough_dir_rel = (
        f"{rom.full_path}/{CATEGORY_UPLOAD_FOLDERS[RomFileCategory.WALKTHROUGH]}"
    )
    base_name = _slugify(guide["title"] or f"gamefaqs-{rom.id}")
    file_name = f"{base_name}.txt"

    # Avoid clobbering an existing walkthrough with the same slug.
    suffix = 1
    while db_rom_handler.get_rom_file_by_path(
        rom_id=rom.id, file_path=walkthrough_dir_rel, file_name=file_name
    ):
        suffix += 1
        file_name = f"{base_name}-{suffix}.txt"

    try:
        await fs_rom_handler.write_file(
            file=guide["text"].encode("utf-8"),
            path=walkthrough_dir_rel,
            filename=file_name,
        )
    except Exception as exc:
        log.error("Error writing GameFAQs walkthrough", exc_info=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error saving the walkthrough",
        ) from exc

    file_location = fs_rom_handler.validate_path(f"{walkthrough_dir_rel}/{file_name}")
    stat = os.stat(file_location)
    # The guide is on disk but nothing references it yet, so drop it again if
    # indexing fails rather than leaving an unreachable file behind.
    try:
        created = db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=file_name,
                file_path=walkthrough_dir_rel,
                file_size_bytes=stat.st_size,
                last_modified=stat.st_mtime,
                category=RomFileCategory.WALKTHROUGH,
            )
        )
        db_rom_handler.upsert_doc_meta(
            rom_file_id=created.id,
            values={
                "source": DocSource.GAMEFAQS,
                "source_url": guide["source_url"],
                "author": guide["author"],
                "title": guide["title"],
            },
        )
    except Exception as exc:
        log.error("Error indexing GameFAQs walkthrough", exc_info=exc)
        with contextlib.suppress(OSError):
            await fs_rom_handler.remove_file(f"{walkthrough_dir_rel}/{file_name}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error saving the walkthrough",
        ) from exc

    log.info(
        f"Saved GameFAQs walkthrough {hl(file_name)} for "
        f"{hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
    )

    return AddedWalkthroughSchema(archived_at=guide["archived_at"])


@protected_route(
    router.delete,
    "/{id}/walkthroughs/files/{file_id}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the rom has no walkthrough file with this `file_id`."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The walkthrough file could not be removed from disk."
        },
    },
)
async def delete_rom_walkthrough_file(
    request: Request,
    id: RomIdPath,
    file_id: Annotated[int, PathVar(description="The ID of the rom file.", ge=1)],
) -> Response:
    """Delete a single walkthrough file from a ROM's walkthrough/ subfolder."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility_label(id), id)

    rom_file = db_rom_handler.get_rom_file_by_id(file_id)
    if (
        not rom_file
        or rom_file.rom_id != rom.id
        or rom_file.category != RomFileCategory.WALKTHROUGH
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Walkthrough file not found",
        )

    file_rel_path = rom_file.full_path

    try:
        await fs_rom_handler.remove_file(file_rel_path)
    except FileNotFoundError:
        log.warning(
            f"Walkthrough file {hl(file_rel_path)} not found on disk; "
            f"removing DB row anyway"
        )
    except Exception as exc:
        log.error(f"Error deleting walkthrough file {hl(file_rel_path)}", exc_info=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error deleting the walkthrough file",
        ) from exc

    # doc_meta and rom_file_user rows cascade on the RomFile delete.
    db_rom_handler.delete_rom_file(file_id)

    log.info(
        f"Deleted walkthrough file {hl(rom_file.file_name)} from "
        f"{hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
    )

    return Response()
