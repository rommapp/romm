#!/bin/sh
# Build the test games. Needs cc65 and sdcc (Debian packages of the same names).
set -eu
cd "$(dirname "$0")"
out="${1:-../dist}"
mkdir -p "${out}"
cl65 -t none -C nes/nrom.cfg -o "${out}/sofa-pong.nes" nes/sofa-pong.s
rm -f nes/*.o

objects="$(mktemp -d)"
trap 'rm -rf "$objects"' EXIT
sdasgb -o "${objects}/crt0.rel" gb/crt0.s
# game_boy <source> <file> <pack flags> <defines>
game_boy() {
	sdcc -msm83 --opt-code-speed ${4:+"$4"} -c -o "${objects}/game.rel" "gb/$1"
	sdcc -msm83 --no-std-crt0 --code-loc 0x200 --data-loc 0xc000 \
		-o "${objects}/game.ihx" "${objects}/crt0.rel" "${objects}/game.rel"
	python3 gb/pack.py ${3:+"$3"} "${objects}/game.ihx" "${out}/$2"
}
game_boy swap-meet.c swap-meet.gb "" ""
game_boy swap-meet.c swap-meet-double.gbc --color -DCOLOR
game_boy swap-meet.c swap-meet-fast.gbc --color "-DCOLOR -DFAST"
game_boy cable-probe.c cable-probe.gb "" ""
