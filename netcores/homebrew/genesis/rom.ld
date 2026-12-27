OUTPUT_FORMAT("elf32-m68k")
ENTRY(_start)
MEMORY {
	rom : ORIGIN = 0x000000, LENGTH = 128K
	ram : ORIGIN = 0xFF0000, LENGTH = 60K
}
SECTIONS {
	.text : { *(.header) *(.text*) *(.rodata*) . = ALIGN(4); } > rom
	_data_rom = LOADADDR(.data);
	.data : { _data_start = .; *(.data*) . = ALIGN(2); _data_end = .; } > ram AT > rom
	.bss (NOLOAD) : { *(.bss*) *(COMMON) } > ram
	/DISCARD/ : { *(.comment) *(.eh_frame) *(.note*) }
}
