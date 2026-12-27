#!/bin/sh
# Build the test games. Needs these Debian packages: cc65, sdcc,
# gcc-m68k-linux-gnu and gcc-mips-linux-gnu.
set -eu
here="$(dirname "$0")"
mkdir -p "${1:-${here}/../dist}"
out="$(cd "${1:-${here}/../dist}" && pwd)"
cd "${here}"
cl65 -t none -C nes/nrom.cfg -o "${out}/sofa-pong.nes" nes/sofa-pong.s
cl65 -t none -C snes/lorom.cfg -o "${out}/sofa-pong.sfc" snes/sofa-pong.s
for chip in SA1 GSU DSP1; do
	cl65 -t none --asm-define "${chip}" -C snes/lorom.cfg \
		-o "${out}/sofa-pong-${chip}.sfc" snes/sofa-pong.s
done
cl65 -t none --cpu huc6280 -C pce/hucard.cfg -o "${out}/sofa-pong.pce" pce/sofa-pong.s
rm -f nes/*.o snes/*.o pce/*.o

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

# Mega Drive
sdasz80 -o "${tmp}/driver.rel" genesis/driver.s
sdldz80 -i "${tmp}/driver.ihx" "${tmp}/driver.rel" >"${tmp}/log"
m68k-linux-gnu-objcopy -I ihex -O binary "${tmp}/driver.ihx" "${tmp}/driver.bin"
for mode in "" -interlaced; do
	m68k-linux-gnu-gcc -m68000 -Os -ffreestanding -fno-pic -fno-builtin -nostdlib \
		-Wl,--build-id=none,--no-warn-execstack -Wa,-I"${tmp}" \
		-D"MODE$(echo "${mode}" | tr - _)" -T genesis/rom.ld \
		-o "${tmp}/genesis.elf" genesis/header.s genesis/sofa-pong.c
	m68k-linux-gnu-objcopy -O binary "${tmp}/genesis.elf" "${out}/sofa-pong${mode}.md"
done

# Master System and Game Gear
sdasz80 -o "${tmp}/crt0.rel" sms/crt0.s
for system in sms gg; do
	sdcc -mz80 --no-std-crt0 --code-loc 0x0200 --data-loc 0xC000 \
		-D"SYSTEM_${system}" -o "${tmp}/${system}.ihx" "${tmp}/crt0.rel" sms/sofa-pong.c
	m68k-linux-gnu-objcopy -I ihex -O binary --gap-fill 0xFF --pad-to 0x10000 \
		"${tmp}/${system}.ihx" "${out}/sofa-pong.${system}"
done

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
