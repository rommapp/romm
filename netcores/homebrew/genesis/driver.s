; The Z80 sound program. It polls the YM2612's timer, streams a few samples of
; the cartridge through its DAC and answers the 68000 with counters, so both
; processors and the sound chip steer each other.
	.module driver
	.area DRIVER (ABS)

YM	= 0x4000
BANK	= 0x6000
PSG	= 0x7F11
TICK	= 0x1F00		; read by the 68000
NOTE	= 0x1F01		; written by the 68000
PITCH	= 0x1F02
NOISE	= 0x1F03
VBLANKS	= 0x1F04
LAST	= 0x1F05

	.org 0
	di
	ld	sp, #0x1FF0
	im	1
	jp	start

	.org 0x38
	push	af
	ld	a, (VBLANKS)
	inc	a
	ld	(VBLANKS), a
	pop	af
	ei
	reti

start:
	ld	b, #9			; the window shows the start of the ROM
	xor	a
bank:
	ld	(BANK), a
	djnz	bank
	ld	hl, #patch
setup:
	ld	a, (hl)
	inc	hl
	or	a
	jr	z, ready
	ld	e, (hl)
	inc	hl
	call	write
	jr	setup
ready:
	ld	de, #0x8000		; the next sample
	exx
	ei
loop:
	ld	a, (YM)
	ld	c, a
	ld	a, (NOISE)
	add	a, c
	rlca
	ld	(NOISE), a
	bit	0, c			; timer A ran out
	jr	z, command
	ld	a, #0x27
	ld	e, #0x15
	call	write
	exx
	ld	a, (de)
	inc	e
	exx
	ld	e, a
	ld	a, #0x2A
	call	write
	ld	hl, #TICK
	inc	(hl)
command:
	ld	a, (NOTE)
	ld	hl, #LAST
	cp	(hl)
	jr	z, loop
	ld	(hl), a
	ld	a, #0x28		; key off, new pitch, key on
	ld	e, #0x00
	call	write
	ld	a, #0xA4
	ld	e, #0x22
	call	write
	ld	a, (PITCH)
	ld	e, a
	ld	a, #0xA0
	call	write
	ld	a, #0x28
	ld	e, #0xF0
	call	write
	ld	a, (PITCH)		; and a PSG tone and noise under it
	and	#0x0F
	or	#0x80
	ld	(PSG), a
	ld	a, #0x12
	ld	(PSG), a
	ld	a, #0x96
	ld	(PSG), a
	ld	a, #0xE5
	ld	(PSG), a
	ld	a, #0xF8
	ld	(PSG), a
	jr	loop

write:					; register a of part one gets e
	ld	(YM), a
	ld	a, e
	ld	(YM + 1), a
busy:
	ld	a, (YM)
	rlca
	jr	c, busy
	ret

patch:					; timer A, LFO, DAC and one FM voice
	.db	0x22, 0x0B, 0x24, 0xE0, 0x25, 0x01, 0x27, 0x15, 0x2B, 0x80
	.db	0x30, 0x71, 0x34, 0x0D, 0x38, 0x33, 0x3C, 0x01
	.db	0x40, 0x23, 0x44, 0x2D, 0x48, 0x26, 0x4C, 0x08
	.db	0x50, 0x5F, 0x54, 0x99, 0x58, 0x5F, 0x5C, 0x94
	.db	0x60, 0x85, 0x64, 0x85, 0x68, 0x05, 0x6C, 0x87
	.db	0x70, 0x02, 0x74, 0x02, 0x78, 0x02, 0x7C, 0x02
	.db	0x80, 0x11, 0x84, 0x11, 0x88, 0x11, 0x8C, 0xA6
	.db	0x90, 0x0A, 0xB0, 0x32, 0xB4, 0xF3
	.db	0
