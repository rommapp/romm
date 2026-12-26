/* Swap Meet: two players own a few things, meet at a table and trade one for
 * another over the link cable. The protocol has the shape the well-known
 * trading games use: whoever calls first clocks the cable, both sides agree on
 * a token before each step, and whole bags cross as one block, a serial
 * interrupt per byte, behind a preamble and with a patch list for the byte
 * that means "nothing yet".
 *
 * COLOR switches to double speed; FAST also clocks the cable at 262 kHz. */
#include <stdint.h>
#include <string.h>

__sfr __at(0x00) JOYP;
__sfr __at(0x01) SB;
__sfr __at(0x02) SC;
__sfr __at(0x04) DIV;
__sfr __at(0x0f) IF;
__sfr __at(0x16) NR21;
__sfr __at(0x17) NR22;
__sfr __at(0x18) NR23;
__sfr __at(0x19) NR24;
__sfr __at(0x24) NR50;
__sfr __at(0x25) NR51;
__sfr __at(0x26) NR52;
__sfr __at(0x40) LCDC;
__sfr __at(0x42) SCY;
__sfr __at(0x43) SCX;
__sfr __at(0x44) LY;
__sfr __at(0x47) BGP;
__sfr __at(0x4d) KEY1;
__sfr __at(0x68) BCPS;
__sfr __at(0x69) BCPD;
__sfr __at(0xff) IE;

#define TILES ((volatile uint8_t *)0x8000)
#define MAP ((volatile uint8_t *)0x9800)
#define RAM_ENABLE (*(volatile uint8_t *)0x0000)
#define RAM_BANK (*(volatile uint8_t *)0x4000)
#define CLOCK_LATCH (*(volatile uint8_t *)0x6000)
#define CLOCK_VALUE (*(volatile uint8_t *)0xa000)

#define A 0x01
#define B 0x02
#define RIGHT 0x10
#define LEFT 0x20
#define UP 0x40
#define DOWN 0x80

#define COLUMNS 20
#define ROWS 18

#define SLOTS 6
#define STARTERS 3
#define MAGIC 0xb0

struct item {
	uint8_t kind;
	uint8_t body[63];
};

struct bag {
	uint8_t magic;
	uint8_t basket;
	uint8_t count;
	uint8_t trades;
	struct item item[SLOTS];
	uint16_t sum;
};

#define SAVED ((struct bag *)0xa000)

#define PREAMBLE 0xfd
#define NOTHING_YET 0xfe
#define LEAD 8
#define PATCHES 24
#define SLACK 24
#define BLOCK (LEAD + sizeof(struct bag) + PATCHES * 2 + SLACK)

/* What the two sides say to each other outside the block. */
#define CALLING 0x01
#define LISTENING 0x02
#define IDLE 0x50
#define READY 0x60
#define PICK 0x70
#define CANCEL 0x0f
#define ANSWER 0x80
#define COMMIT 0xa0
#define SETTLE 5

#if defined(FAST)
#define CLOCK 0x83
#else
#define CLOCK 0x81
#endif

enum { NOBODY, MASTER, SLAVE };

/* Set by crt0: 0x11 on a Game Boy Color. */
uint8_t console;

static volatile uint8_t ticked;
static volatile uint8_t role, received, heard, answer;
static volatile uint8_t in_block;
static volatile uint16_t block_at;
static uint8_t outgoing[BLOCK + 1], incoming[BLOCK + 1];

static uint8_t held, pressed, last_heard;
static uint8_t row_next;
static uint8_t screen[ROWS][COLUMNS];
static struct bag mine, theirs;

/* Three by five pixels each, one octal digit a row, from space to Z. */
static const uint16_t FONT[59] = {
	0, 022202, 0, 077777, 0, 0, 0, 0, 0, 0, 052525, 0, 0, 000700, 000002, 0,
	075557, 026227, 061247, 061216, 055711, 074616, 034757, 071122, 075757,
	075716, 002020, 0, 0, 070707, 042124, 061202, 072727, 025755, 065656,
	034443, 065556, 074647, 074644, 034553, 055755, 072227, 011152, 055655,
	044447, 057755, 065555, 025552, 065644, 025563, 065655, 034216, 072222,
	055557, 055552, 055775, 055255, 055222, 071247,
};

static const char *const NAMES[7] = {
	"-", "APPLE", "PEAR", "PLUM", "RUBY", "OPAL", "JADE",
};

void on_vblank(void) __interrupt
{
	ticked = 1;
}

void on_serial(void) __interrupt
{
	uint8_t in = SB;

	if (in_block) {
		incoming[block_at] = in;
		block_at++;
		if (block_at == BLOCK)
			in_block = 0;
		if (role == SLAVE) {
			SB = in_block ? outgoing[block_at] : answer;
			SC = 0x80;
		}
	} else {
		heard = in;
		if (role == SLAVE) {
			SB = answer;
			SC = 0x80;
		}
	}
	received = 1;
}

static void copy_row(uint8_t *to, const uint8_t *from) __naked
{
	to; from; /* de, bc */
	__asm
	ld l, c
	ld h, b
	ld c, #20
00001$:
	ld a, (hl+)
	ld (de), a
	inc de
	dec c
	jr nz, 00001$
	ret
	__endasm;
}

/* Waits for the next picture, then redraws three rows and reads the pad. */
static void frame(void)
{
	uint8_t i, now;

	while (!ticked)
		__asm__("halt\nnop");
	ticked = 0;
	for (i = 0; i < 3; i++) {
		copy_row((uint8_t *)MAP + (uint16_t)row_next * 32, screen[row_next]);
		if (++row_next == ROWS)
			row_next = 0;
	}
	JOYP = 0x20;
	now = JOYP;
	now = JOYP;
	now = (uint8_t)(~now << 4);
	JOYP = 0x10;
	i = JOYP;
	i = JOYP;
	i = JOYP;
	now |= ~i & 0x0f;
	JOYP = 0x30;
	pressed = now & ~held;
	held = now;
}

static void put(uint8_t x, uint8_t y, const char *text)
{
	uint8_t *at = &screen[y][x];

	while (*text)
		*at++ = *text++ - 32;
}

static void put_number(uint8_t x, uint8_t y, uint8_t value)
{
	screen[y][x] = '0' - 32 + value / 10 % 10;
	screen[y][x + 1] = '0' - 32 + value % 10;
}

static void clear(void)
{
	memset(screen, 0, sizeof(screen));
}

static void beep(uint8_t pitch)
{
	NR21 = 0x80;
	NR22 = 0xa2;
	NR23 = pitch;
	NR24 = 0x86;
}

static void show_bag(uint8_t x, const struct bag *bag)
{
	uint8_t i;

	for (i = 0; i < bag->count; i++)
		put(x, 4 + i, NAMES[bag->item[i].kind]);
}

/* Fletcher's sum over everything before `sum`. */
static uint16_t sum_of(const struct bag *bag)
{
	const uint8_t *at = (const uint8_t *)bag;
	uint8_t low = 0, high = 0;
	uint16_t i;

	for (i = 0; i < sizeof(*bag) - 2; i++) {
		low += *at++;
		high += low;
	}
	return (uint16_t)high << 8 | low;
}

static void save(void)
{
	mine.sum = sum_of(&mine);
	RAM_BANK = 0;
	memcpy(SAVED, &mine, sizeof(mine));
}

static void choose_basket(void)
{
	uint8_t basket = 0, i, j, seed;

	put(2, 2, "PICK YOUR BASKET");
	put(4, 6, "FRUIT");
	put(4, 8, "STONES");
	do {
		frame();
		if (pressed & (UP | DOWN)) {
			basket ^= 1;
			beep(0x40);
		}
		put(2, 6, basket ? " " : ">");
		put(2, 8, basket ? ">" : " ");
	} while (!(pressed & A));

	memset(&mine, 0, sizeof(mine));
	mine.magic = MAGIC;
	mine.basket = basket;
	mine.count = STARTERS;
	for (i = 0; i < STARTERS; i++) {
		mine.item[i].kind = 1 + basket * STARTERS + i;
		seed = mine.item[i].kind * 37;
		for (j = 0; j < sizeof(mine.item[i].body); j++) {
			seed = seed * 5 + 1;
			mine.item[i].body[j] = seed;
		}
		/* The byte the block may not carry as it is. */
		mine.item[i].body[7 + i] = NOTHING_YET;
	}
	save();
}

/* Sends one token and leaves the last one heard in `last_heard`. */
static void token(uint8_t out)
{
	uint8_t wait;

	last_heard = 0;
	answer = out;
	if (role == MASTER) {
		received = 0;
		SB = out;
		SC = CLOCK;
		for (wait = 255; wait && !received; wait--)
			;
	}
	frame();
	if (received) {
		received = 0;
		last_heard = heard;
	}
}

static void arm(uint8_t out)
{
	answer = out;
	received = 0;
	SB = out;
	SC = 0x80;
}

/* Listens a while, calls once, and repeats. B gives up. */
static uint8_t negotiate(void)
{
	uint8_t wait;

	in_block = 0;
	role = NOBODY;
	for (;;) {
		arm(LISTENING);
		for (wait = 3 + (DIV & 3); wait; wait--) {
			frame();
			if (pressed & B) {
				SC = 0;
				return 0;
			}
			if (received && heard == CALLING) {
				role = SLAVE;
				arm(IDLE);
				return 1;
			}
		}
		if (received)
			continue;
		SB = CALLING;
		SC = CLOCK;
		frame();
		if (received && heard == LISTENING) {
			role = MASTER;
			/* Time for the other side to notice it was called. */
			for (wait = 4; wait; wait--)
				frame();
			return 1;
		}
	}
}

/* Repeats `out` until the other side says something of the same kind, then a
 * little longer so that it hears this side too. */
static uint8_t agree(uint8_t out)
{
	uint8_t said, more;

	do {
		token(out);
		said = last_heard;
	} while ((said & 0xf0) != (out & 0xf0));
	for (more = SETTLE; more; more--)
		token(out);
	return said & 0x0f;
}

static void wait_frames(uint8_t count)
{
	while (count--)
		frame();
}

static uint8_t swap_bags(void)
{
	uint8_t *at, *patch, *into;
	uint8_t count = 0, wait, high;
	uint16_t i, where;

	mine.sum = sum_of(&mine);
	memset(outgoing, NOTHING_YET, sizeof(outgoing));
	memset(outgoing, PREAMBLE, LEAD);
	at = outgoing + LEAD;
	memcpy(at, &mine, sizeof(mine));
	patch = at + sizeof(mine);
	memset(patch, 0x7f, PATCHES * 2);
	for (i = 0; i < sizeof(mine); i++, at++)
		if (*at == NOTHING_YET && count < PATCHES) {
			*at = 0xff;
			*patch++ = i >> 7;
			*patch++ = i & 0x7f;
			count++;
		}

	block_at = 0;
	__critical {
		in_block = 1;
		SB = outgoing[0];
		if (role == SLAVE)
			SC = 0x80;
	}
	if (role == MASTER) {
		wait_frames(8);
		for (i = 0; i < BLOCK; i++) {
			received = 0;
			SB = outgoing[i];
			SC = CLOCK;
			while (!received)
				;
			/* The other side's interrupt has to load its next byte. */
			for (wait = 120; wait; wait--)
				__asm__("nop");
		}
	} else {
		for (i = 0; in_block; i++) {
			if (i == 600)
				return 0;
			frame();
		}
	}
	received = 0;

	for (at = incoming; *at == PREAMBLE || *at >= NOTHING_YET || *at == READY ||
	                    *at == READY + 1; at++)
		if (at == incoming + BLOCK - sizeof(theirs))
			return 0;
	into = (uint8_t *)&theirs;
	memcpy(into, at, sizeof(theirs));
	patch = at + sizeof(theirs);
	for (wait = 0; wait < PATCHES; wait++) {
		high = *patch++;
		if (high == 0x7f)
			break;
		where = (uint16_t)high << 7 | *patch++;
		if (where < sizeof(theirs))
			into[where] = NOTHING_YET;
	}
	return theirs.magic == MAGIC && theirs.sum == sum_of(&theirs);
}

static void end_link(const char *text)
{
	role = NOBODY;
	SC = 0;
	put(1, 14, text);
	put(1, 16, "A TO GO ON");
	do
		frame();
	while (!(pressed & A));
}

static void trade(void)
{
	uint8_t row = 0, theirs_row, said;

	clear();
	put(1, 1, "LINKING...");
	if (!negotiate())
		return;
	agree(READY);
	put(1, 1, role == MASTER ? "SWAPPING BAGS M" : "SWAPPING BAGS S");
	if (!swap_bags()) {
		end_link("BAD BLOCK");
		return;
	}
	beep(0x90);
	put(1, 1, "GIVE WHICH?    ");
	put(2, 3, "YOU");
	put(12, 3, "FRIEND");
	show_bag(2, &mine);
	show_bag(12, &theirs);
	do {
		token(IDLE);
		screen[4 + row][1] = 0;
		if ((pressed & DOWN) && row + 1 < mine.count)
			row++;
		if ((pressed & UP) && row)
			row--;
		screen[4 + row][1] = '>' - 32;
		if (pressed & B) {
			agree(PICK | CANCEL);
			end_link("NO TRADE");
			return;
		}
	} while (!(pressed & A));
	put(1, 1, "WAITING...     ");
	theirs_row = agree(PICK | row);
	if (theirs_row >= theirs.count) {
		end_link("NO TRADE");
		return;
	}
	screen[4 + theirs_row][11] = '>' - 32;
	put(1, 1, "A YES  B NO    ");
	do
		token(IDLE);
	while (!(pressed & (A | B)));
	said = pressed & A;
	put(1, 1, "WAITING...     ");
	if (!(agree(ANSWER | said) & said)) {
		end_link("NO TRADE");
		return;
	}
	agree(COMMIT);
	memcpy(&mine.item[row], &theirs.item[theirs_row], sizeof(struct item));
	mine.trades++;
	save();
	beep(0xc0);
	end_link("TRADED AND SAVED");
}

static uint8_t clock_part(uint8_t which)
{
	uint8_t value;

	RAM_BANK = 8 + which;
	value = CLOCK_VALUE;
	RAM_BANK = 0;
	return value;
}

static void room(void)
{
	uint8_t x = 3, y = 12, wait = 0, i;

	clear();
	for (i = 0; i < COLUMNS; i++)
		screen[2][i] = screen[17][i] = '#' - 32;
	for (i = 2; i < ROWS; i++)
		screen[i][0] = screen[i][COLUMNS - 1] = '#' - 32;
	put(8, 6, "====");
	put(1, 0, "TRADES");
	put_number(8, 0, mine.trades);
	show_bag(2, &mine);
	for (;;) {
		screen[y][x] = '@' - 32;
		frame();
		CLOCK_LATCH = 0;
		CLOCK_LATCH = 1;
		put_number(12, 0, clock_part(1));
		screen[0][14] = ':' - 32;
		put_number(15, 0, clock_part(0));
		screen[y][x] = 0;
		if (wait)
			wait--;
		else if (held & (UP | DOWN | LEFT | RIGHT)) {
			if ((held & UP) && y > 7)
				y--;
			else if ((held & DOWN) && y < 16)
				y++;
			if ((held & LEFT) && x > 1)
				x--;
			else if ((held & RIGHT) && x < 18)
				x++;
			wait = 4;
			beep(0x20);
		}
		if ((pressed & A) && y == 7 && x > 7 && x < 12)
			return;
	}
}

static void draw_font(void)
{
	volatile uint8_t *to = TILES;
	uint8_t glyph, line, bits;
	uint16_t shape;

	for (glyph = 0; glyph < 59; glyph++) {
		shape = FONT[glyph];
		for (line = 0; line < 8; line++) {
			bits = 0;
			if (line < 5) {
				if (shape & 0x4000)
					bits |= 0xc0;
				if (shape & 0x2000)
					bits |= 0x30;
				if (shape & 0x1000)
					bits |= 0x0c;
				shape <<= 3;
			}
			*to++ = bits;
			*to++ = bits;
		}
	}
}

void main(void)
{
	uint16_t i;

	while (LY != 145)
		;
	LCDC = 0;
#if defined(COLOR)
	if (console == 0x11) {
		KEY1 = 1;
		JOYP = 0x30;
		__asm__("stop\nnop");
	}
#endif
	draw_font();
	for (i = 0; i < 1024; i++)
		MAP[i] = 0;
	BGP = 0xe4;
	BCPS = 0x80;
	BCPD = 0xdf;
	BCPD = 0x7b;
	for (i = 0; i < 6; i++)
		BCPD = i < 4 ? 0x52 : 0;
	SCX = SCY = 0;
	NR52 = 0x80;
	NR50 = 0x77;
	NR51 = 0xff;
	RAM_ENABLE = 0x0a;
	RAM_BANK = 0;
	LCDC = 0x91;
	IF = 0;
	IE = 0x09;
	__asm__("ei");

	memcpy(&mine, SAVED, sizeof(mine));
	if (mine.magic != MAGIC || mine.sum != sum_of(&mine))
		choose_basket();
	for (;;) {
		room();
		trade();
	}
}
