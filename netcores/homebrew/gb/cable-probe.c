/* Drives the serial port the wrong way on purpose and saves what came in.
 *
 * A clocks sixteen bytes out. B waits for one byte. START begins a byte on
 * the internal clock, gives it up at once and waits for the other side. The
 * save holds the interrupts counted, the bytes read, then the bytes read. */
#include <stdint.h>

__sfr __at(0x00) JOYP;
__sfr __at(0x01) SB;
__sfr __at(0x02) SC;
__sfr __at(0x0f) IF;
__sfr __at(0x40) LCDC;
__sfr __at(0xff) IE;

#define RAM_ENABLE (*(volatile uint8_t *)0x0000)
#define SAVE ((volatile uint8_t *)0xa000)

uint8_t console;
static volatile uint8_t ticked, received;

void on_vblank(void) __interrupt
{
	ticked = 1;
}

void on_serial(void) __interrupt
{
	received = 1;
	SAVE[0]++;
}

static void keep(void)
{
	uint8_t at = SAVE[1]++;

	SAVE[2 + at] = SB;
}

static void await(void)
{
	while (!received)
		;
	keep();
}

void main(void)
{
	uint8_t held = 0, now, pressed, i;

	RAM_ENABLE = 0x0a;
	for (i = 0; i < 64; i++)
		SAVE[i] = 0;
	LCDC = 0x91;
	IF = 0;
	IE = 0x09;
	__asm__("ei");
	for (;;) {
		while (!ticked)
			;
		ticked = 0;
		JOYP = 0x10;
		now = JOYP;
		now = JOYP;
		now = ~JOYP & 0x0f;
		pressed = now & ~held;
		held = now;
		received = 0;
		if (pressed & 1) {
			for (i = 0; i < 16; i++) {
				received = 0;
				SB = 0xc0 + i;
				SC = 0x81;
				await();
			}
		}
		if (pressed & 2) {
			SB = 0x5a;
			SC = 0x80;
			await();
		}
		if (pressed & 8) {
			SB = 0x11;
			SC = 0x81;
			SB = 0x5a;
			SC = 0x80;
			await();
		}
	}
}
