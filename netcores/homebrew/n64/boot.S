/* Header, boot stub and exception entry. The stub replaces the IPL3 and only
 * suits an emulator: it neither starts RDRAM nor carries a CIC checksum. */
	.set noreorder
	.set noat

	.section .header, "a"
	.word 0x80371240
	.word 0x0000000f
	.word 0x80000400
	.word 0x00001444
	.word 0, 0, 0, 0
	.ascii "SOFA HOCKEY         "
	.word 0
	.word 0x0000004e
	.word 0x53484500

	.section .ipl3, "ax"
	/* Runs at 0xa4000040: copies the program from ROM and enters it. */
	lui   $t0, 0xa460
	li    $t1, 0x400
	sw    $t1, 0($t0)
	lui   $t1, 0x1000
	ori   $t1, 0x1000
	sw    $t1, 4($t0)
	la    $t1, load_size - 1
	sw    $t1, 12($t0)
1:	lw    $t1, 16($t0)
	andi  $t1, 3
	bnez  $t1, 1b
	nop
	la    $t0, _start
	jr    $t0
	nop

	.section .start, "ax"
	.globl _start
_start:
	la    $t0, bss_start
	la    $t1, bss_end
1:	sw    $zero, 0($t0)
	addiu $t0, 4
	sltu  $t2, $t0, $t1
	bnez  $t2, 1b
	nop
	la    $sp, stack_top
	/* Copy the vectors over the TLB refill and the general entry. */
	la    $t0, vector
	li    $t2, 4
	lui   $t1, 0x8000
1:	lw    $t3, 0($t0)
	sw    $t3, 0($t1)
	sw    $t3, 0x180($t1)
	addiu $t0, 4
	addiu $t2, -1
	bnez  $t2, 1b
	addiu $t1, 4
	jal   main
	nop
2:	b     2b
	nop

vector:
	la    $k0, exception
	jr    $k0
	nop

exception:
	la    $k0, saved
	sw    $1, 4($k0)
	.irp n, 2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,28,29,30,31
	sw    $\n, (\n * 4)($k0)
	.endr
	mflo  $t0
	mfhi  $t1
	sw    $t0, 0($k0)
	sw    $t1, 104($k0)
	la    $sp, exception_stack_top
	mfc0  $a0, $13
	jal   on_exception
	mfc0  $a1, $14
	mtc0  $v0, $14
	la    $k0, saved
	lw    $t0, 0($k0)
	lw    $t1, 104($k0)
	mtlo  $t0
	mthi  $t1
	.irp n, 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,28,29,30,31
	lw    $\n, (\n * 4)($k0)
	.endr
	eret

	/* Sleeps until on_exception moves the return address to idle_end. */
	.globl idle_enable, idle_start, idle_end
idle_enable:
	mfc0  $t0, $12
	ori   $t0, 1
	mtc0  $t0, $12
idle_start:
	b     idle_start
	nop
idle_end:
	jr    $ra
	nop

	/* void tlb_write(index, hi, lo0, lo1) */
	.globl tlb_write
tlb_write:
	mtc0  $a0, $0
	mtc0  $a1, $10
	mtc0  $a2, $2
	mtc0  $a3, $3
	mtc0  $zero, $5
	nop
	tlbwi
	nop
	jr    $ra
	nop

	/* Two versions of one routine, loaded in turn to the same address. */
	.section .overlays, "ax"
	.globl overlay_a, overlay_b, overlay_end
overlay_a:
	sll   $v0, $a0, 5
	xor   $v0, $v0, $a0
	jr    $ra
	addiu $v0, 0x1234
	.balign 64
overlay_b:
	srl   $v0, $a0, 3
	addu  $v0, $v0, $a0
	jr    $ra
	xori  $v0, 0x4321
	.balign 64
overlay_end:

	.section .bss
	.balign 16
saved:	.space 128
	.space 8192
stack_top:
	.space 4096
exception_stack_top:
	.space 16
