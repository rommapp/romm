; Start-up code, interrupts and the cartridge header.
	.module crt0
	.globl	_main
	.globl	_on_irq

	.area _HEADER (ABS)
	.org 0
	di
	im	1
	ld	sp, #0xDFF0
	jp	start

	.org 0x38
	push	af
	push	bc
	push	de
	push	hl
	push	ix
	push	iy
	call	_on_irq
	pop	iy
	pop	ix
	pop	hl
	pop	de
	pop	bc
	pop	af
	ei
	reti

	.org 0x66			; the pause button
	retn

	.org 0x100
start:
	ld	hl, #0xC000
	ld	de, #0xC001
	ld	bc, #0x1FEF
	ld	(hl), #0
	ldir
	xor	a			; the mapper: banks 0, 1 and 2
	ld	(0xFFFC), a
	ld	(0xFFFD), a
	inc	a
	ld	(0xFFFE), a
	inc	a
	ld	(0xFFFF), a
	jp	_main

	.org 0x7FF0
	.ascii	"TMR SEGA"
	.db	0, 0, 0, 0, 0, 0, 0
	.db	0x4C

	.area _CODE
	.area _DATA
