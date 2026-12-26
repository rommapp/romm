; Vectors and start-up. pack.py writes the cartridge header around the entry.
	.module crt0
	.globl _main, _on_vblank, _on_serial, _console

	.area _HEADER (ABS)
	.org 0x40
	jp _on_vblank
	.org 0x58
	jp _on_serial
	.org 0x100
	nop
	jp start

	.org 0x150
start:
	di
	ld sp, #0xe000
	ld b, a
	ld hl, #0xc000
	ld de, #0x1f00
clear:
	xor a
	ld (hl+), a
	dec de
	ld a, d
	or e
	jr nz, clear
	ld a, b
	ld (_console), a
	call _main
stop:
	jr stop

	.area _CODE
	.area _HOME
	.area _DATA
	.area _BSS
