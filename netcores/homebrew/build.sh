#!/bin/sh
# Build the test games. Needs these Debian packages: cc65, sdcc and
# gcc-mips-linux-gnu.
set -eu
here="$(dirname "$0")"
mkdir -p "${1:-${here}/../dist}"
out="$(cd "${1:-${here}/../dist}" && pwd)"
cd "${here}"
cl65 -t none -C nes/nrom.cfg -o "${out}/sofa-pong.nes" nes/sofa-pong.s
cl65 -t none --cpu huc6280 -C pce/hucard.cfg -o "${out}/sofa-pong.pce" pce/sofa-pong.s
rm -f nes/*.o pce/*.o

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

# Game Boy
sdasgb -o "${tmp}/crt0.rel" gb/crt0.s
# game_boy <source> <file> <pack flag> [define...]
game_boy() {
	source="gb/$1" target="${out}/$2" pack="$3"
	shift 3
	sdcc -msm83 --opt-code-speed "$@" -c -o "${tmp}/game.rel" "${source}"
	sdcc -msm83 --no-std-crt0 --code-loc 0x200 --data-loc 0xc000 \
		-o "${tmp}/game.ihx" "${tmp}/crt0.rel" "${tmp}/game.rel"
	python3 gb/pack.py ${pack:+"${pack}"} "${tmp}/game.ihx" "${target}"
}
game_boy swap-meet.c swap-meet.gb ""
game_boy swap-meet.c swap-meet-double.gbc --color -DCOLOR
game_boy swap-meet.c swap-meet-fast.gbc --color -DCOLOR -DFAST
game_boy cable-probe.c cable-probe.gb ""

# Nintendo 64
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
