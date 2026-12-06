"""Build minimal Windows executables that carry a version resource, standing in
for real installers in tests."""

import struct
from collections.abc import Sequence

from utils.pe_version_info import (
    HIGH_BIT,
    PE32_MAGIC,
    RESOURCE_DIRECTORY_INDEX,
    RT_VERSION,
    RVA_COUNT_OFFSETS,
)

_PE_OFFSET = 0x40
_SECTION_RVA = 0x1000
_SECTION_OFFSET = 0x200
_LANGUAGE_EN_US = 0x409


def _pad4(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def _version_node(
    key: str, value: bytes = b"", *, text: bool = False, children: bytes = b""
) -> bytes:
    """One VS_VERSIONINFO node: header, key, value, then its children."""
    value_length = len(value) // 2 if text else len(value)
    # The key starts after the 6-byte header, and padding aligns from the node start.
    key_bytes = _pad4(b"\0" * 6 + key.encode("utf-16-le") + b"\0\0")[6:]
    payload = key_bytes + _pad4(value) + children
    length = 6 + len(payload)
    return struct.pack("<HHH", length, value_length, int(text)) + payload


def version_block(*tables: dict[str, str]) -> bytes:
    """A VS_VERSIONINFO block with one string table per dict, in order."""
    string_tables = b"".join(
        _pad4(
            _version_node(
                f"{0x0409 + index:04x}04b0",
                children=b"".join(
                    _pad4(
                        _version_node(
                            name, value.encode("utf-16-le") + b"\0\0", text=True
                        )
                    )
                    for name, value in table.items()
                ),
            )
        )
        for index, table in enumerate(tables)
    )
    fixed_file_info = struct.pack("<I", 0xFEEF04BD) + b"\0" * 48
    return _version_node(
        "VS_VERSION_INFO",
        fixed_file_info,
        children=_version_node("StringFileInfo", children=string_tables),
    )


def _resource_section(
    resources: Sequence[tuple[int, int, bytes, int | None]],
) -> bytes:
    """A three-level resource tree (type, name, language), one data entry per
    resource of (type ID, name ID, data, declared size)."""

    def directory(entries: Sequence[tuple[int, int]]) -> bytes:
        return struct.pack("<IIHHHH", 0, 0, 0, 0, 0, len(entries)) + b"".join(
            struct.pack("<II", entry_id, target) for entry_id, target in entries
        )

    resources = sorted(resources, key=lambda resource: resource[:2])
    # Root, then per resource a name directory, a language directory and a data entry.
    subtree_size = 24 + 24 + 16
    root_size = 16 + 8 * len(resources)
    data_start = root_size + subtree_size * len(resources)
    root = directory(
        [
            (resource_type, HIGH_BIT | (root_size + subtree_size * index))
            for index, (resource_type, *_) in enumerate(resources)
        ]
    )
    subtrees = b""
    blobs = b""
    for index, (_, name, data, declared_size) in enumerate(resources):
        base = root_size + subtree_size * index
        subtrees += (
            directory([(name, HIGH_BIT | (base + 24))])
            + directory([(_LANGUAGE_EN_US, base + 48)])
            + struct.pack(
                "<IIII",
                _SECTION_RVA + data_start + len(blobs),
                len(data) if declared_size is None else declared_size,
                0,
                0,
            )
        )
        blobs += _pad4(data)
    return root + subtrees + blobs


def pe_file(
    strings: dict[str, str] | None = None,
    *,
    magic: int = PE32_MAGIC,
    extra_tables: tuple[dict[str, str], ...] = (),
    resource_type: int = RT_VERSION,
    with_resources: bool = True,
    trailing_bytes: int = 0,
    declared_size: int | None = None,
    extra_resources: Sequence[tuple[int, int, bytes]] = (),
) -> bytes:
    """A PE executable whose only section holds a version resource.

    Args:
        strings: The first string table's entries.
        magic: PE32 or PE32+.
        extra_tables: Further string tables, as other languages would add.
        resource_type: The resource's type ID; anything but 16 hides it.
        with_resources: If False, the resource directory is left empty.
        trailing_bytes: Zero bytes appended, standing in for an installer's payload.
        declared_size: The size the data entry claims, instead of the block's own.
        extra_resources: Further resources, as (type ID, name ID, data).
    """
    block = version_block(strings or {}, *extra_tables)
    section = (
        _resource_section(
            [
                (resource_type, 1, block, declared_size),
                *((kind, name, data, None) for kind, name, data in extra_resources),
            ]
        )
        if with_resources
        else b""
    )

    optional_size = 224 if magic == PE32_MAGIC else 240
    rva_count_offset = RVA_COUNT_OFFSETS[magic]
    optional = bytearray(optional_size)
    struct.pack_into("<H", optional, 0, magic)
    struct.pack_into("<I", optional, rva_count_offset, 16)
    if with_resources:
        struct.pack_into(
            "<II",
            optional,
            rva_count_offset + 4 + 8 * RESOURCE_DIRECTORY_INDEX,
            _SECTION_RVA,
            len(section),
        )

    coff = struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, optional_size, 0)
    section_header = struct.pack(
        "<8sIIIIIIHHI",
        b".rsrc",
        len(section),
        _SECTION_RVA,
        len(section),
        _SECTION_OFFSET,
        0,
        0,
        0,
        0,
        0,
    )
    dos_header = bytearray(_PE_OFFSET)
    dos_header[:2] = b"MZ"
    struct.pack_into("<I", dos_header, 0x3C, _PE_OFFSET)

    headers = bytes(dos_header) + b"PE\0\0" + coff + bytes(optional) + section_header
    headers += b"\0" * (_SECTION_OFFSET - len(headers))
    return headers + section + b"\0" * trailing_bytes
