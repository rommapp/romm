#!/bin/sh
# Build the test games. Needs cc65 for the NES and gcc-mips-linux-gnu for the N64
# (Debian packages); a console whose compiler is missing is skipped.
set -eu
cd "$(dirname "$0")"
out="${1:-../dist}"
mkdir -p "$out"

if command -v cl65 >/dev/null; then
	cl65 -t none -C nes/nrom.cfg -o "$out/sofa-pong.nes" nes/sofa-pong.s
	rm -f nes/*.o
else
	echo "cc65 is missing: no NES game" >&2
fi

n64() {
	name="$1"
	shift
	mips-linux-gnu-gcc -march=vr4300 -mabi=32 -mfix4300 -mhard-float \
		-ffreestanding -G0 -mno-abicalls -fno-pic -nostdlib -O2 \
		-fno-strict-aliasing -mno-check-zero-division -Wall "$@" \
		-Wl,--build-id=none -T n64/n64.ld n64/boot.S n64/sofa-hockey.c \
		-o "$out/$name.elf"
	mips-linux-gnu-objcopy -O binary "$out/$name.elf" "$out/$name.z64"
	rm "$out/$name.elf"
}

if command -v mips-linux-gnu-gcc >/dev/null; then
	n64 sofa-hockey
	# The same game with every spare instruction used, as a slow real one.
	n64 sofa-hockey-heavy -DHEAVY
else
	echo "gcc-mips-linux-gnu is missing: no N64 game" >&2
fi
