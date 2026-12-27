/* Sofa Pong for the Master System and Game Gear: mode 4, line interrupts, the
 * PSG, the FM unit, cartridge memory behind the Sega mapper.
 * Up and down move a paddle, 1 or 2 makes it faster. */
#define BOTTOM 176
#define P2_X 232
#include "../common/pong.h"

__sfr __at 0x7E VCOUNTER;
__sfr __at 0x7F HCOUNTER;
__sfr __at 0x7F PSG;
__sfr __at 0xBE VDP_DATA;
__sfr __at 0xBF VDP_CTRL;
__sfr __at 0xDC PAD_A;
__sfr __at 0xDD PAD_B;
__sfr __at 0x3F IO_CTRL;
__sfr __at 0xF0 FM_REG;
__sfr __at 0xF1 FM_DATA;
__sfr __at 0xF2 FM_ON;

#define MAPPER_CTRL (*(volatile u8 *)0xFFFC)
#define SRAM ((volatile u8 *)0x8000)

static volatile u8 vblanked;
static u8 lines;
static volatile u16 noise;
static u8 beep;

static void vdp_reg(u8 reg, u8 value)
{
	VDP_CTRL = value;
	VDP_CTRL = 0x80 | reg;
}

static void vdp_address(u16 address)
{
	VDP_CTRL = address & 0xFF;
	VDP_CTRL = address >> 8;
}

static u8 refresh(void) __naked
{
	__asm
	ld	a, r
	ld	l, a
	ret
	__endasm;
}

void on_irq(void)
{
	u8 status = VDP_CTRL;

	if (status & 0x80) {
		lines = 0;
		vdp_reg(8, 0);
		vblanked = 1;
	} else {
		/* The play field waves between its first and last line. */
		lines++;
		vdp_reg(8, lines & 1 ? frame >> 3 & 3 : 0);
	}
	noise = noise * 3 + status + refresh() + HCOUNTER;
}

static void put_tile(u8 x, u8 y, u8 tile)
{
	vdp_address(0x7800 + (y * 32 + x) * 2);
	VDP_DATA = tile;
	VDP_DATA = 0;
}

static void load_video(void)
{
	static const u8 setup[] = {0x36, 0xA0, 0xFF, 0xFF, 0xFF,
	                           0xFF, 0xFB, 0x00, 0x00, 0x00, 24};
	u16 n;
	u8 i, row;

	for (i = 0; i < sizeof(setup); i++)
		vdp_reg(i, setup[i]);
	vdp_address(0x4000);
	for (n = 0; n < 0x4000; n++)
		VDP_DATA = 0;
	vdp_address(0x4000);
	for (i = 0; i < 15; i++)
		for (row = 0; row < 8; row++) {
			VDP_DATA = glyphs[i][row];
			VDP_DATA = 0;
			VDP_DATA = 0;
			VDP_DATA = 0;
		}
	for (n = 0; n < 32 * 24; n++)
		put_tile(n & 31, n >> 5, TILE_BLANK);
	for (i = 0; i < 32; i++) {
		put_tile(i, 2, TILE_WALL);
		put_tile(i, 22, TILE_WALL);
	}
	for (i = 3; i < 22; i++)
		put_tile(16, i, TILE_NET);
	vdp_address(0xC000);
	for (i = 0; i < 32; i++) {
#ifdef SYSTEM_gg
		VDP_DATA = i == 1 ? 0xFF : i == 17 ? 0xF4 : 0x00;
		VDP_DATA = i & 1 ? 0x0F : 0x02;
#else
		VDP_DATA = i == 1 ? 0x3F : i == 17 ? 0x0F : 0x10;
#endif
	}
}

static void fm(u8 reg, u8 value)
{
	u8 i;

	FM_REG = reg;
	FM_DATA = value;
	for (i = 0; i < 4; i++)
		;
}

static void load_sound(void)
{
	FM_ON = 1;
	fm(0x00, 0x61); /* an instrument of our own, and the drums */
	fm(0x01, 0x21);
	fm(0x02, 0x1A);
	fm(0x03, 0x05);
	fm(0x04, 0xF4);
	fm(0x05, 0xB3);
	fm(0x06, 0x24);
	fm(0x07, 0x17);
	fm(0x16, 0x20);
	fm(0x17, 0x50);
	fm(0x18, 0xC0);
	fm(0x26, 0x05);
	fm(0x27, 0x05);
	fm(0x28, 0x01);
	fm(0x30, 0x02);
}

static void sound(void)
{
	if (hit) {
		beep = 6;
		fm(0x20, 0x00);
		fm(0x10, 0x80 + (u8)ball_y);
		fm(0x20, 0x15);
		fm(0x0E, 0x20);
		fm(0x0E, 0x20 | 1 << (score[0] % 5));
		PSG = 0x80 | (ball_y & 15);
		PSG = 0x0A;
		PSG = 0x92;
		PSG = 0xE4;
		PSG = 0xF6;
	} else if (beep && !--beep) {
		PSG = 0x9F;
		PSG = 0xFF;
	}
}

static void read_pads(void)
{
	u8 a, b;

	IO_CTRL = 0xFF;
	a = ~PAD_A;
	b = ~PAD_B;
	pad[0] = (a & 0x01 ? PAD_UP : 0) | (a & 0x02 ? PAD_DOWN : 0) |
	         (a & 0x30 ? PAD_FAST : 0);
	pad[1] = (a & 0x40 ? PAD_UP : 0) | (a & 0x80 ? PAD_DOWN : 0) |
	         (b & 0x0C ? PAD_FAST : 0);
}

static void draw(void)
{
	u8 p, i;

	vdp_address(0x7F00);
	for (p = 0; p < 2; p++)
		for (i = 0; i < 4; i++)
			VDP_DATA = paddle_y[p] + i * 8 - 1;
	VDP_DATA = ball_y - 1;
	VDP_DATA = 0xD0;
	vdp_address(0x7F80);
	for (p = 0; p < 2; p++)
		for (i = 0; i < 4; i++) {
			VDP_DATA = p ? P2_X : P1_X;
			VDP_DATA = TILE_PADDLE;
		}
	VDP_DATA = ball_x;
	VDP_DATA = TILE_BALL;
	put_tile(12, 4, score[0]);
	put_tile(20, 4, score[1]);
}

/* Feeds the beam, the refresh counter and saved memory back into the game. */
static void mix(void)
{
	noise += VCOUNTER;
	if (serve == 20 && !(noise & 1))
		vel_y = -vel_y;
	MAPPER_CTRL = 0x08;
	SRAM[0] = 'S';
	SRAM[2] = noise;
	SRAM[3] = noise >> 8;
	SRAM[4 + (frame & 15)] ^= score[0] * 16 + score[1];
	noise += SRAM[4 + (ball_y & 15)];
	MAPPER_CTRL = 0x00;
}

void main(void)
{
	load_video();
	load_sound();
	pong_start();
	paddle_y[0] = paddle_y[1] = 80;
	MAPPER_CTRL = 0x08;
	SRAM[1]++;
	MAPPER_CTRL = 0x00;
	vdp_reg(1, 0xE0);
	__asm__("ei");
	for (;;) {
		while (!vblanked)
			;
		vblanked = 0;
		__asm__("di");
		draw();
		__asm__("ei");
		read_pads();
		pong_update();
		mix();
		sound();
	}
}
