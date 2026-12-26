#!/usr/bin/env python3
"""Turn SDCC's Intel hex into a 32 KiB Game Boy cartridge image."""

import argparse
from pathlib import Path

ROM_SIZE = 0x8000
MBC3_TIMER_RAM_BATTERY = 0x10
RAM_8K = 0x02


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ihx", type=Path)
    parser.add_argument("rom", type=Path)
    parser.add_argument("--color", action="store_true")
    args = parser.parse_args()

    rom = bytearray(b"\xff" * ROM_SIZE)
    for line in args.ihx.read_text().split():
        record = bytes.fromhex(line[1:])
        address = record[1] << 8 | record[2]
        if record[3] == 0:
            rom[address : address + record[0]] = record[4 : 4 + record[0]]

    # The logo at 0x104 stays blank: only a real console's boot ROM asks for it.
    rom[0x104:0x150] = bytes(0x4C)
    rom[0x134:0x13E] = b"SWAP MEET\0"
    rom[0x143] = 0x80 if args.color else 0
    rom[0x147] = MBC3_TIMER_RAM_BATTERY
    rom[0x149] = RAM_8K
    rom[0x14D] = -sum(byte + 1 for byte in rom[0x134:0x14D]) & 0xFF
    total = sum(rom) & 0xFFFF
    rom[0x14E:0x150] = total.to_bytes(2, "big")
    args.rom.write_bytes(rom)


if __name__ == "__main__":
    main()
