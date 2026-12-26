ENTRY(_start)
SECTIONS
{
	/* Only the file offsets of the first two matter. */
	.header 0x70000000 : AT(0x0) { *(.header) }
	.ipl3 0xa4000040 : AT(0x40) { *(.ipl3) }
	.text 0x80000400 : AT(0x1000) { *(.start) *(.text*) }
	.rodata ALIGN(16) : AT(0x1000 + ADDR(.rodata) - 0x80000400) { *(.rodata*) }
	.data ALIGN(16) : AT(0x1000 + ADDR(.data) - 0x80000400) { *(.data*) *(.sdata*) *(.lit*) *(.overlays) . = ALIGN(16); data_end = .; }
	.bss (NOLOAD) : { bss_start = .; *(.bss*) *(.sbss*) *(COMMON) . = ALIGN(16); bss_end = .; }
	load_size = data_end - 0x80000400;
	/DISCARD/ : { *(.reginfo) *(.MIPS.abiflags) *(.pdr) *(.comment) *(.note*) *(.gnu.attributes) }
}
