from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from streaming_form_data import StreamingFormDataParser
from tests.auth_helpers import bearer

from handler.database import db_rom_handler
from handler.filesystem import fs_resource_handler
from models.rom import Rom, RomFile, RomFileCategory

PDF_BYTES = b"%PDF-1.4\n%mock pdf\n%%EOF"
MD_BYTES = b"# Manual\n\nSome **markdown** content.\n"


@pytest.fixture
def manual_fs_resources(tmp_path: Path, mocker: MockerFixture):
    """Mock fs_resource_handler so /manuals (resources path) writes to tmp_path."""
    resources_dir = tmp_path / "resources"
    resources_dir.mkdir()

    def validate_path(path: str) -> Path:
        target = resources_dir / Path(path).name
        return target

    mocker.patch.object(fs_resource_handler, "validate_path", validate_path)
    mocker.patch.object(
        fs_resource_handler,
        "make_directory",
        AsyncMock(return_value=None),
    )
    return resources_dir


@pytest.fixture
def manual_fs_folder(game_folder_on_disk: Path) -> Path:
    """The ROM's manual folder inside a real temp library."""
    media_dir = game_folder_on_disk / "manual"
    media_dir.mkdir()
    return media_dir


# ---------- POST /api/roms/{id}/manuals (resources) ----------


def test_upload_manual_to_resources_success(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": "manual.pdf"},
        files={"manual.pdf": ("manual.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    written = manual_fs_resources / f"{rom.id}.pdf"
    assert written.exists()
    assert written.read_bytes() == PDF_BYTES
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.path_manual == f"{rom.fs_resources_path}/manual/{rom.id}.pdf"
    assert refreshed.locked_fields == ["url_manual"]


def test_upload_markdown_manual_to_resources_preserves_extension(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": "README.md"},
        files={"README.md": ("README.md", MD_BYTES, "text/markdown")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    written = manual_fs_resources / f"{rom.id}.md"
    assert written.exists()
    assert written.read_bytes() == MD_BYTES
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.path_manual == f"{rom.fs_resources_path}/manual/{rom.id}.md"


@pytest.mark.parametrize("ext", [".cbz", ".cbr"])
def test_upload_comic_archive_manual_to_resources(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
    ext: str,
):
    name = f"manual{ext}"
    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": name},
        files={name: (name, b"PK\x03\x04", "application/octet-stream")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert (manual_fs_resources / f"{rom.id}{ext}").exists()
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.path_manual == f"{rom.fs_resources_path}/manual/{rom.id}{ext}"


def test_upload_manual_to_resources_rejects_unsupported_extension(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": "manual.exe"},
        files={
            "manual.exe": ("manual.exe", b"not allowed", "application/octet-stream")
        },
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Unsupported manual file type" in response.json()["detail"]


def test_upload_manual_to_resources_drops_stale_other_extension(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
):
    # A prior PDF manual exists; uploading a Markdown one should remove it so
    # the single primary manual stays unambiguous.
    (manual_fs_resources / f"{rom.id}.pdf").write_bytes(PDF_BYTES)

    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": "README.md"},
        files={"README.md": ("README.md", MD_BYTES, "text/markdown")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert (manual_fs_resources / f"{rom.id}.md").exists()
    assert not (manual_fs_resources / f"{rom.id}.pdf").exists()


def test_upload_manual_to_resources_failure_keeps_other_extension(
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
    mocker: MockerFixture,
):
    (manual_fs_resources / f"{rom.id}.pdf").write_bytes(PDF_BYTES)
    mocker.patch.object(
        StreamingFormDataParser,
        "data_received",
        side_effect=RuntimeError("stream broke"),
    )

    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={**bearer(access_token), "x-upload-filename": "README.md"},
        files={"README.md": ("README.md", MD_BYTES, "text/markdown")},
    )

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert (manual_fs_resources / f"{rom.id}.pdf").read_bytes() == PDF_BYTES
    assert not (manual_fs_resources / f"{rom.id}.md").exists()


def test_upload_manual_to_resources_rom_not_found(
    client: TestClient,
    access_token: str,
    manual_fs_resources: Path,
):
    response = client.post(
        "/api/roms/999999/manuals",
        headers={**bearer(access_token), "x-upload-filename": "manual.pdf"},
        files={"manual.pdf": ("manual.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


# ---------- POST /api/roms/{id}/manuals/files (folder) ----------


def test_upload_manual_to_folder_success(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={**bearer(access_token), "x-upload-filename": "english.pdf"},
        files={"english.pdf": ("english.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    written = manual_fs_folder / "english.pdf"
    assert written.exists()
    assert written.read_bytes() == PDF_BYTES

    rom_after = db_rom_handler.get_rom(game_folder_rom.id)
    assert rom_after is not None
    manual_files = [f for f in rom_after.files if f.category == RomFileCategory.MANUAL]
    assert len(manual_files) == 1
    assert manual_files[0].file_name == "english.pdf"
    assert manual_files[0].file_path == f"{game_folder_rom.full_path}/manual"
    assert manual_files[0].file_size_bytes == len(PDF_BYTES)


@pytest.mark.parametrize("name", ["issue.cbz", "issue.cbr"])
def test_upload_comic_archive_manual_to_folder(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
    name: str,
):
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={**bearer(access_token), "x-upload-filename": name},
        files={name: (name, b"PK\x03\x04", "application/octet-stream")},
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert (manual_fs_folder / name).exists()


def test_upload_manual_to_folder_upserts_on_reupload(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    for _ in range(2):
        response = client.post(
            f"/api/roms/{game_folder_rom.id}/manuals/files",
            headers={**bearer(access_token), "x-upload-filename": "english.pdf"},
            files={"english.pdf": ("english.pdf", PDF_BYTES, "application/pdf")},
        )
        assert response.status_code == status.HTTP_201_CREATED

    rom_after = db_rom_handler.get_rom(game_folder_rom.id)
    assert rom_after is not None
    manual_files = [f for f in rom_after.files if f.category == RomFileCategory.MANUAL]
    assert len(manual_files) == 1


# Single-file auto-convert on upload is covered in test_convert_to_folder.py.


def test_upload_manual_to_folder_rejects_non_pdf(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={**bearer(access_token), "x-upload-filename": "manual.exe"},
        files={"manual.exe": ("manual.exe", b"not a pdf", "application/octet-stream")},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "Unsupported manual file type" in response.json()["detail"]


# ---------- POST /api/roms/{id}/manuals/redownload ----------


def test_redownload_manual_no_url(
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals/redownload",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "No scraped manual URL" in response.json()["detail"]


@pytest.mark.parametrize("url", ["\thttps://example.com/m.pdf", "ftp://example.com/m"])
def test_redownload_manual_from_a_url_it_cant_fetch(
    client: TestClient,
    access_token: str,
    rom: Rom,
    mocker: MockerFixture,
    url: str,
):
    db_rom_handler.update_rom(rom.id, {"url_manual": url, "path_manual": "kept.pdf"})
    get_manual = mocker.patch.object(fs_resource_handler, "get_manual", AsyncMock())

    response = client.post(
        f"/api/roms/{rom.id}/manuals/redownload",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    get_manual.assert_not_awaited()


def test_redownload_manual_success(
    client: TestClient,
    access_token: str,
    rom: Rom,
    mocker: MockerFixture,
):
    db_rom_handler.update_rom(
        rom.id,
        {
            "url_manual": "https://screenscraper.fr/api/manual.pdf",
            "locked_fields": ["url_manual"],
        },
    )
    fake_path = f"{rom.fs_resources_path}/manual/{rom.id}.pdf"
    mocker.patch.object(
        fs_resource_handler,
        "get_manual",
        AsyncMock(return_value=fake_path),
    )

    response = client.post(
        f"/api/roms/{rom.id}/manuals/redownload",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.path_manual == fake_path
    assert refreshed.locked_fields == []


# ---------- DELETE /api/roms/{id}/manuals (resources) ----------


def test_delete_manual_no_manual_returns_404(
    client: TestClient,
    access_token: str,
    rom: Rom,
    mocker: MockerFixture,
):
    mocker.patch.object(
        fs_resource_handler,
        "manual_exists",
        lambda _rom: False,
    )

    response = client.delete(
        f"/api/roms/{rom.id}/manuals",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_manual_success(
    client: TestClient,
    access_token: str,
    rom: Rom,
    mocker: MockerFixture,
):
    db_rom_handler.update_rom(
        rom.id,
        {
            "path_manual": f"{rom.fs_resources_path}/manual/{rom.id}.pdf",
            "url_manual": "https://screenscraper.fr/api/manual.pdf",
            "locked_fields": ["url_manual"],
        },
    )
    mocker.patch.object(fs_resource_handler, "manual_exists", lambda _rom: True)
    remove_mock = AsyncMock(return_value=None)
    mocker.patch.object(fs_resource_handler, "remove_manual", remove_mock)

    response = client.delete(
        f"/api/roms/{rom.id}/manuals",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    remove_mock.assert_awaited_once()
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.path_manual == ""
    assert refreshed.url_manual == ""
    assert refreshed.locked_fields == []


# ---------- DELETE /api/roms/{id}/manuals/files/{file_id} ----------


def test_delete_manual_file_success(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    file_path = f"{game_folder_rom.full_path}/manual"
    (manual_fs_folder / "english.pdf").write_bytes(PDF_BYTES)
    manual_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=game_folder_rom.id,
            file_name="english.pdf",
            file_path=file_path,
            file_size_bytes=len(PDF_BYTES),
            category=RomFileCategory.MANUAL,
        )
    )

    response = client.delete(
        f"/api/roms/{game_folder_rom.id}/manuals/files/{manual_file.id}",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert db_rom_handler.get_rom_file_by_id(manual_file.id) is None
    assert not (manual_fs_folder / "english.pdf").exists()


def test_delete_manual_file_wrong_rom_returns_404(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    rom: Rom,
    manual_fs_folder: Path,
):
    manual_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=game_folder_rom.id,
            file_name="english.pdf",
            file_path=f"{game_folder_rom.full_path}/manual",
            file_size_bytes=len(PDF_BYTES),
            category=RomFileCategory.MANUAL,
        )
    )

    response = client.delete(
        f"/api/roms/{rom.id}/manuals/files/{manual_file.id}",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_manual_file_wrong_category_returns_404(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    not_manual = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=game_folder_rom.id,
            file_name="savegame.dat",
            file_path=f"{game_folder_rom.full_path}/saves",
            file_size_bytes=10,
            category=RomFileCategory.GAME,
        )
    )

    response = client.delete(
        f"/api/roms/{game_folder_rom.id}/manuals/files/{not_manual.id}",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


# ---------- permissions ----------


def test_upload_manual_to_resources_forbidden_viewer(
    client: TestClient,
    viewer_access_token: str,
    rom: Rom,
    manual_fs_resources: Path,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals",
        headers={
            **bearer(viewer_access_token),
            "x-upload-filename": "manual.pdf",
        },
        files={"manual.pdf": ("manual.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_upload_manual_to_folder_forbidden_viewer(
    client: TestClient,
    viewer_access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={
            **bearer(viewer_access_token),
            "x-upload-filename": "english.pdf",
        },
        files={"english.pdf": ("english.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_redownload_manual_forbidden_viewer(
    client: TestClient,
    viewer_access_token: str,
    rom: Rom,
):
    response = client.post(
        f"/api/roms/{rom.id}/manuals/redownload",
        headers=bearer(viewer_access_token),
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_delete_manual_file_forbidden_viewer(
    client: TestClient,
    viewer_access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    manual_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=game_folder_rom.id,
            file_name="english.pdf",
            file_path=f"{game_folder_rom.full_path}/manual",
            file_size_bytes=len(PDF_BYTES),
            category=RomFileCategory.MANUAL,
        )
    )

    response = client.delete(
        f"/api/roms/{game_folder_rom.id}/manuals/files/{manual_file.id}",
        headers=bearer(viewer_access_token),
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


# ---------- path traversal ----------


def test_upload_manual_file_rejects_dotdot_filename(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={**bearer(access_token), "x-upload-filename": ".."},
        files={"..": ("..", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_upload_manual_file_rejects_path_components(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    """Path components in the upload filename must be rejected with 400."""
    response = client.post(
        f"/api/roms/{game_folder_rom.id}/manuals/files",
        headers={
            **bearer(access_token),
            "x-upload-filename": "../../evil.pdf",
        },
        files={"../../evil.pdf": ("evil.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not (manual_fs_folder.parent / "evil.pdf").exists()
    assert not (manual_fs_folder / "evil.pdf").exists()


def test_delete_manual_file_tolerates_missing_disk_file(
    client: TestClient,
    access_token: str,
    game_folder_rom: Rom,
    manual_fs_folder: Path,
):
    # Don't create the file on disk; DELETE should still drop the row.
    manual_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=game_folder_rom.id,
            file_name="missing.pdf",
            file_path=f"{game_folder_rom.full_path}/manual",
            file_size_bytes=len(PDF_BYTES),
            category=RomFileCategory.MANUAL,
        )
    )

    response = client.delete(
        f"/api/roms/{game_folder_rom.id}/manuals/files/{manual_file.id}",
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert db_rom_handler.get_rom_file_by_id(manual_file.id) is None
