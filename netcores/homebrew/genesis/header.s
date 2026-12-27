| Vectors, the cartridge header and the start-up code.
	.section .header, "ax"
	.globl _start
	.long	0x00FFFE00, _start
	.rept 26
	.long	ignore
	.endr
	.long	hint, ignore, vint, ignore
	.rept 32
	.long	ignore
	.endr
	.ascii	"SEGA MEGA DRIVE "
	.ascii	"ROMM    2026.DEC"
	.ascii	"SOFA PONG                                       "
	.ascii	"SOFA PONG                                       "
	.ascii	"GM 00000000-00"
	.word	0
	.ascii	"J6              "
	.long	0, 0x0001FFFF, 0x00FF0000, 0x00FFFFFF
	.ascii	"RA"
	.byte	0xF8, 0x20
	.long	0x00200001, 0x00203FFF
	.ascii	"            "
	.ascii	"                                        "
	.ascii	"JUE             "

_start:
	move	#0x2700, %sr
	move.b	0xA10001, %d0
	andi.b	#0x0F, %d0
	beq.s	1f
	move.l	#0x53454741, 0xA14000
1:
	lea	0x00FF0000, %a0
	move.w	#0x3F7F, %d0
2:
	clr.l	(%a0)+
	dbra	%d0, 2b
	lea	_data_rom, %a0
	lea	_data_start, %a1
	lea	_data_end, %a2
3:
	cmpa.l	%a2, %a1
	bcc.s	4f
	move.w	(%a0)+, (%a1)+
	bra.s	3b
4:
	jmp	main

vint:
	movem.l	%d0-%d7/%a0-%a6, -(%sp)
	jsr	on_vint
	movem.l	(%sp)+, %d0-%d7/%a0-%a6
	rte
hint:
	movem.l	%d0-%d1/%a0-%a1, -(%sp)
	jsr	on_hint
	movem.l	(%sp)+, %d0-%d1/%a0-%a1
	rte
ignore:
	rte

	.section .rodata
	.globl	z80_program, z80_program_end
z80_program:
	.incbin	"driver.bin"
z80_program_end:
	.even
