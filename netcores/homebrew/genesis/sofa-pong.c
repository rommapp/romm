/* Sofa Pong for the Mega Drive: both processors, the YM2612 with its timer and
 * DAC, the PSG, all three VDP DMA modes, line interrupts and battery memory.
 * Up and down move a paddle, A or B makes it faster. */
#define BOTTOM 208
#define P2_X 296
#include "../common/pong.h"

typedef volatile u8 *port8;
typedef volatile u16 *port16;
typedef volatile unsigned long *port32;

#define VDP_DATA (*(port16)0xC00000)
#define VDP_CTRL (*(port16)0xC00004)
#define VDP_CTRL32 (*(port32)0xC00004)
#define HV_COUNTER (*(port16)0xC00008)
#define Z80_BUS (*(port16)0xA11100)
#define Z80_RESET (*(port16)0xA11200)
#define Z80_RAM ((port8)0xA00000)
#define SRAM ((port8)0x200001)
#define SRAM_ON (*(port8)0xA130F1)

#define PLANE_A 0xC000
#define PLANE_B 0xE000
#define SPRITES 0xF000
#define HSCROLL 0xF400

extern const u8 z80_program[], z80_program_end[];

static volatile u8 vblanked;
static volatile u16 lines;
static u16 noise;
static u8 notes;
static u16 sprites[9 * 4];
static u16 scroll[224 * 2];

static void vdp_reg(u8 reg, u8 value) { VDP_CTRL = 0x8000 | reg << 8 | value; }

static void vdp_address(unsigned long address, unsigned long code)
{
	VDP_CTRL32 = code | (address & 0x3FFF) << 16 | address >> 14;
}
#define VRAM_WRITE 0x40000000
#define CRAM_WRITE 0xC0000000
#define VSRAM_WRITE 0x40000010

static void dma_length(u16 length)
{
	vdp_reg(19, length & 0xFF);
	vdp_reg(20, length >> 8);
}

static void dma_wait(void)
{
	while (VDP_CTRL & 2)
		;
}

static void dma_upload(const void *from, unsigned long address, u16 words)
{
	unsigned long source = (unsigned long)from >> 1;

	dma_length(words);
	vdp_reg(21, source & 0xFF);
	vdp_reg(22, source >> 8 & 0xFF);
	vdp_reg(23, source >> 16 & 0x7F);
	vdp_address(address, VRAM_WRITE | 0x80);
}

static void dma_copy(u16 from, u16 to, u16 bytes)
{
	vdp_reg(15, 1);
	dma_length(bytes);
	vdp_reg(21, from & 0xFF);
	vdp_reg(22, from >> 8);
	vdp_reg(23, 0xC0);
	vdp_address(to, 0xC0);
	dma_wait();
	vdp_reg(15, 2);
}

static void dma_fill(u16 to, u16 bytes, u8 value)
{
	vdp_reg(15, 1);
	dma_length(bytes);
	vdp_reg(23, 0x80);
	vdp_address(to, VRAM_WRITE | 0x80);
	VDP_DATA = value << 8 | value;
	dma_wait();
	vdp_reg(15, 2);
}

static void z80_hold(void)
{
	Z80_BUS = 0x100;
	while (Z80_BUS & 0x100)
		;
}

static void put_tile(u16 plane, u8 x, u8 y, u16 tile)
{
	vdp_address(plane + (y * 64 + x) * 2, VRAM_WRITE);
	VDP_DATA = tile;
}

static void load_video(void)
{
	static const u8 setup[] = {
		0x04, 0x74, PLANE_A >> 10, 0x00, PLANE_B >> 13, SPRITES >> 9, 0, 0,
		0, 0, 15, 0x03, 0x81, HSCROLL >> 10, 0, 2, 0x01, 0, 0,
	};
	u8 i, row, x, y;

	for (i = 0; i < sizeof(setup); i++)
		vdp_reg(i, setup[i]);
	dma_fill(0, 0xFFFF, 0);
	vdp_address(0x20, VRAM_WRITE);
	for (i = 0; i < 15; i++)
		for (row = 0; row < 8; row++) {
			u8 bits = glyphs[i][row];
			unsigned long pixels = 0;
			for (x = 0; x < 8; x++)
				pixels = pixels << 4 | (bits >> (7 - x) & 1);
			VDP_DATA = pixels >> 16;
			VDP_DATA = pixels;
		}
	for (x = 0; x < 64; x++) {
		put_tile(PLANE_A, x, 2, 1 + TILE_WALL);
		put_tile(PLANE_A, x, 26, 1 + TILE_WALL);
	}
	for (y = 3; y < 26; y++)
		put_tile(PLANE_A, 20, y, 1 + TILE_NET);
	for (y = 0; y < 28; y++)
		for (x = y & 3; x < 64; x += 4)
			put_tile(PLANE_B, x, y, 0x2000 | (1 + TILE_NET));
	vdp_address(0, CRAM_WRITE);
	for (i = 0; i < 64; i++)
		VDP_DATA = i == 1 ? 0xEEE : i == 17 ? 0x444 : i == 33 ? 0x0EE : i == 49 ? 0x06E : 0;
}

static void load_sound(void)
{
	const u8 *from;
	port8 to = Z80_RAM;

	Z80_BUS = 0x100;
	Z80_RESET = 0x100;
	while (Z80_BUS & 0x100)
		;
	for (from = z80_program; from < z80_program_end; from++)
		*to++ = *from;
	for (to = Z80_RAM + 0x1F00; to < Z80_RAM + 0x1F10; to++)
		*to = 0;
	Z80_RESET = 0;
	Z80_BUS = 0;
	for (noise = 0; noise < 20; noise++)
		__asm__("nop");
	Z80_RESET = 0x100;
}

static void load_save(void)
{
	SRAM_ON = 1;
	if (SRAM[0] != 'S') {
		SRAM[0] = 'S';
		SRAM[2] = 0;
	}
	SRAM[2]++;
}

/* Reads up to the six-button step, whose counter lives inside the pad. */
static u8 read_pad(u8 port)
{
	port8 data = (port8)(0xA10003 + port * 2);
	u8 low, high, i;

	*(port8)(0xA10009 + port * 2) = 0x40;
	for (i = 0; i < 3; i++) {
		*data = 0x40;
		__asm__("nop\n\tnop");
		high = *data;
		*data = 0x00;
		__asm__("nop\n\tnop");
		low = *data;
	}
	*data = 0x40;
	__asm__("nop\n\tnop");
	noise += *data & 0x0F;
	*data = 0x00;
	high = ~high;
	low = ~low;
	return (high & 1 ? PAD_UP : 0) | (high & 2 ? PAD_DOWN : 0) |
	       ((high & 0x10) || (low & 0x10) ? PAD_FAST : 0);
}

void on_hint(void)
{
	lines++;
	vdp_address(0, CRAM_WRITE);
	VDP_DATA = lines << 9 & 0xE00;
	noise ^= HV_COUNTER;
}

void on_vint(void)
{
	u16 i;

	lines = 0;
	dma_upload(sprites, SPRITES, sizeof(sprites) / 2);
	for (i = 0; i < 224; i++) {
		scroll[i * 2] = 0;
		scroll[i * 2 + 1] = (i & 16 ? frame : -frame) >> 1;
	}
	dma_upload(scroll, HSCROLL, sizeof(scroll) / 2);
	put_tile(PLANE_A, 17, 4, 1 + score[0]);
	put_tile(PLANE_A, 23, 4, 1 + score[1]);
	vdp_address(2, VSRAM_WRITE);
	VDP_DATA = frame >> 2;
	dma_copy(0x20 + TILE_NET * 32, 0x20 + TILE_NET * 32 + 0x400, 32);
	vblanked = 1;
}

static void put_sprite(u8 i, int x, int y, u8 size, u16 tile)
{
	sprites[i * 4] = y + 128;
	sprites[i * 4 + 1] = size << 8 | (i == 8 ? 0 : i + 1);
	sprites[i * 4 + 2] = tile;
	sprites[i * 4 + 3] = x + 128;
}

static void draw(void)
{
	u8 p, i;

	for (p = 0; p < 2; p++)
		for (i = 0; i < 4; i++)
			put_sprite(p * 4 + i, p ? P2_X : P1_X, paddle_y[p] + i * 8, 0,
			           (pad[p] & PAD_FAST ? 0x6000 : 0x4000) | (1 + TILE_PADDLE));
	put_sprite(8, ball_x, ball_y, 0, 0x4000 | (1 + TILE_BALL));
}

/* Feeds the sound program's counters and the beam back into the game. */
static void talk(void)
{
	z80_hold();
	noise = noise * 5 + Z80_RAM[0x1F00] + (Z80_RAM[0x1F03] << 8);
	noise ^= Z80_RAM[0x1F04];
	if (hit) {
		Z80_RAM[0x1F02] = 0x40 + (ball_y >> 1);
		Z80_RAM[0x1F01] = ++notes;
	}
	Z80_BUS = 0;
	noise += HV_COUNTER;
	if (serve == 20 && !(noise & 1))
		vel_y = -vel_y;
	SRAM[4] = score[0];
	SRAM[6] = score[1];
	SRAM[8] = noise;
	SRAM[10] = noise >> 8;
	SRAM[12] = frame;
}

void main(void)
{
	load_video();
	load_sound();
	load_save();
	pong_start();
	draw();
	vdp_reg(0, 0x14);
#ifdef MODE_interlaced
	/* Shadows and double resolution, as split screens use; the art is not. */
	vdp_reg(12, 0x8F);
#endif
	__asm__("move #0x2300, %sr");
	for (;;) {
		while (!vblanked)
			;
		vblanked = 0;
		pad[0] = read_pad(0);
		pad[1] = read_pad(1);
		pong_update();
		talk();
		draw();
	}
}
