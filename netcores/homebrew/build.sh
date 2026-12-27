#!/bin/sh
# Build the test games. Needs cc65, sdcc and gcc-mips-linux-gnu
# (Debian packages of the same names).
set -eu
cd "$(dirname "$0")"
out="${1:-../dist}"
mkdir -p "${out}"
cl65 -t none -C nes/nrom.cfg -o "${out}/sofa-pong.nes" nes/sofa-pong.s
rm -f nes/*.o

objects="$(mktemp -d)"
trap 'rm -rf "$objects"' EXIT
sdasgb -o "${objects}/crt0.rel" gb/crt0.s
# game_boy <source> <file> <pack flag> [define...]
game_boy() {
	source="gb/$1" target="${out}/$2" pack="$3"
	shift 3
	sdcc -msm83 --opt-code-speed "$@" -c -o "${objects}/game.rel" "${source}"
	sdcc -msm83 --no-std-crt0 --code-loc 0x200 --data-loc 0xc000 \
		-o "${objects}/game.ihx" "${objects}/crt0.rel" "${objects}/game.rel"
	python3 gb/pack.py ${pack:+"${pack}"} "${objects}/game.ihx" "${target}"
}
game_boy swap-meet.c swap-meet.gb ""
game_boy swap-meet.c swap-meet-double.gbc --color -DCOLOR
game_boy swap-meet.c swap-meet-fast.gbc --color -DCOLOR -DFAST
game_boy cable-probe.c cable-probe.gb ""

n64() {
	name="$1"
	shift
	mips-linux-gnu-gcc -march=vr4300 -mabi=32 -mfix4300 -mhard-float \
		-ffreestanding -G0 -mno-abicalls -fno-pic -nostdlib -O2 \
		-fno-strict-aliasing -mno-check-zero-division -Wall "$@" \
		-Wl,--build-id=none -T n64/n64.ld n64/boot.S n64/sofa-hockey.c \
		-o "${out}/${name}.elf"
	mips-linux-gnu-objcopy -O binary "${out}/${name}.elf" "${out}/${name}.z64"
	rm "${out}/${name}.elf"
}

n64 sofa-hockey
# The same game with every spare instruction used, as a slow real one.
n64 sofa-hockey-heavy -DHEAVY
