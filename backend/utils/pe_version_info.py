"""Read resources out of a Windows executable, such as its version strings.

Only the headers and the resource asked for are read, so file size does not matter.
"""

import struct
from pathlib import Path
from typing import BinaryIO, Final

# The PE format caps a file at 96 sections.
_MAX_SECTIONS: Final[int] = 96
RESOURCE_DIRECTORY_INDEX: Final[int] = 2
RT_RCDATA: Final[int] = 10
RT_VERSION: Final[int] = 16
PE32_MAGIC: Final[int] = 0x10B
PE32_PLUS_MAGIC: Final[int] = 0x20B
# The offset of NumberOfRvaAndSizes in the optional header, per format.
RVA_COUNT_OFFSETS: Final[dict[int, int]] = {PE32_MAGIC: 92, PE32_PLUS_MAGIC: 108}
HIGH_BIT: Final[int] = 0x80000000
# A real version block is a few KB; a corrupt size must not pull in a whole installer.
_MAX_VERSION_BLOCK_SIZE: Final[int] = 64 * 1024


class MalformedFileError(Exception):
    pass


def read_exact(fh: BinaryIO, offset: int, size: int) -> bytes:
    fh.seek(offset)
    data = fh.read(size)
    if len(data) != size:
        raise MalformedFileError("truncated file")
    return data


def _resource_section(fh: BinaryIO) -> tuple[int, int, int]:
    """The resource directory's RVA, plus the RVA and file offset of the section
    holding it, so RVAs inside the directory map to file offsets."""
    if read_exact(fh, 0, 2) != b"MZ":
        raise MalformedFileError("no DOS header")
    (pe_offset,) = struct.unpack("<I", read_exact(fh, 0x3C, 4))
    if read_exact(fh, pe_offset, 4) != b"PE\0\0":
        raise MalformedFileError("no PE signature")

    coff = pe_offset + 4
    section_count, optional_size = struct.unpack("<H12xH", read_exact(fh, coff + 2, 16))
    optional = coff + 20
    (magic,) = struct.unpack("<H", read_exact(fh, optional, 2))
    rva_count_offset = RVA_COUNT_OFFSETS.get(magic)
    if rva_count_offset is None:
        raise MalformedFileError("unknown optional header")

    (rva_count,) = struct.unpack("<I", read_exact(fh, optional + rva_count_offset, 4))
    if rva_count <= RESOURCE_DIRECTORY_INDEX:
        raise MalformedFileError("no resource directory")
    directory = optional + rva_count_offset + 4 + 8 * RESOURCE_DIRECTORY_INDEX
    resource_rva, resource_size = struct.unpack("<II", read_exact(fh, directory, 8))
    if not resource_rva or not resource_size:
        raise MalformedFileError("no resources")

    sections = optional + optional_size
    for index in range(min(section_count, _MAX_SECTIONS)):
        virtual_size, virtual_address, raw_size, raw_offset = struct.unpack(
            "<IIII", read_exact(fh, sections + 40 * index + 8, 16)
        )
        if (
            virtual_address
            <= resource_rva
            < virtual_address + max(virtual_size, raw_size)
        ):
            return resource_rva, virtual_address, raw_offset

    raise MalformedFileError("resource directory outside every section")


def _resource_data(
    fh: BinaryIO, resource_type: int, resource_name: int | None, max_size: int
) -> bytes:
    """The data of a resource, in its first language, by type and name ID."""
    resource_rva, section_rva, section_offset = _resource_section(fh)

    def offset_of(rva: int) -> int:
        return section_offset + rva - section_rva

    root = offset_of(resource_rva)

    def first_entry(directory: int, wanted_id: int | None = None) -> int:
        """The offset field of a directory's first entry, or its entry for an ID."""
        named, ids = struct.unpack("<HH", read_exact(fh, root + directory + 12, 4))
        entries = read_exact(fh, root + directory + 16, 8 * (named + ids))
        for name, target in struct.iter_unpack("<II", entries):
            if wanted_id is None or (not name & HIGH_BIT and name == wanted_id):
                return int(target)
        raise MalformedFileError("no such resource")

    # Type, then name, then language: the first two levels point at directories.
    entry = first_entry(0, resource_type)
    for wanted_id in (resource_name, None):
        if not entry & HIGH_BIT:
            raise MalformedFileError("resource tree too shallow")
        entry = first_entry(entry & ~HIGH_BIT, wanted_id)
    if entry & HIGH_BIT:
        raise MalformedFileError("resource tree too deep")

    data_rva, data_size = struct.unpack("<II", read_exact(fh, root + entry, 8))
    if data_size > max_size:
        raise MalformedFileError("resource too large")
    return read_exact(fh, offset_of(data_rva), data_size)


def read_resource(
    path: Path, resource_type: int, resource_name: int, max_size: int
) -> bytes | None:
    """The data of one of an executable's resources.

    Args:
        path: The executable to read.
        resource_type: The resource type ID, such as RT_RCDATA.
        resource_name: The resource's numeric name.
        max_size: The largest resource returned.

    Returns:
        The resource's data, or None when the file is not a PE executable, has no
        such resource, or the resource is larger than `max_size`.
    """
    try:
        with path.open("rb") as fh:
            return _resource_data(fh, resource_type, resource_name, max_size)
    except (MalformedFileError, struct.error, OSError):
        return None


def _align(offset: int) -> int:
    return (offset + 3) & ~3


def _node(block: bytes, start: int) -> tuple[str, int, int, int]:
    """A version node's key, the offset of its value, its value length field,
    and the offset where the node ends."""
    length, value_length, _ = struct.unpack_from("<HHH", block, start)
    end = start + length
    if length < 6 or end > len(block):
        raise MalformedFileError("version node overruns its block")

    key_start = start + 6
    key_end = key_start
    while key_end + 1 < end and block[key_end : key_end + 2] != b"\0\0":
        key_end += 2
    key = block[key_start:key_end].decode("utf-16-le", "replace")
    return key, _align(key_end + 2), value_length, end


def _children(block: bytes, start: int, end: int) -> list[int]:
    offsets: list[int] = []
    offset = _align(start)
    while offset + 6 <= end:
        (length,) = struct.unpack_from("<H", block, offset)
        if not length:
            break
        offsets.append(offset)
        offset = _align(offset + length)
    return offsets


def _string_value(block: bytes, start: int, end: int) -> str:
    """Read up to the terminator: some builders count bytes in the length
    field instead of characters, so the length is not trusted."""
    raw = block[start:end]
    terminator = next(
        (i for i in range(0, len(raw) - 1, 2) if raw[i : i + 2] == b"\0\0"),
        len(raw) - len(raw) % 2,
    )
    return raw[:terminator].decode("utf-16-le", "replace").strip()


def _parse_strings(block: bytes) -> dict[str, str]:
    key, value_start, fixed_info_length, end = _node(block, 0)
    if key != "VS_VERSION_INFO":
        raise MalformedFileError("not a version resource")

    strings: dict[str, str] = {}
    for info in _children(block, value_start + fixed_info_length, end):
        info_key, info_value, _, info_end = _node(block, info)
        if info_key != "StringFileInfo":
            continue
        for table in _children(block, info_value, info_end):
            _, table_value, _, table_end = _node(block, table)
            for entry in _children(block, table_value, table_end):
                name, value_start, _, entry_end = _node(block, entry)
                # The first table wins when several languages repeat a key.
                strings.setdefault(name, _string_value(block, value_start, entry_end))
    return strings


def read_version_strings(path: Path) -> dict[str, str]:
    """The version resource's strings (CompanyName, ProductName, ...).

    Args:
        path: The executable to read.

    Returns:
        Each string by its key, or an empty dict when the file is not a PE
        executable or carries no version resource.
    """
    try:
        with path.open("rb") as fh:
            block = _resource_data(fh, RT_VERSION, None, _MAX_VERSION_BLOCK_SIZE)
        return _parse_strings(block)
    except (MalformedFileError, struct.error, OSError):
        return {}
