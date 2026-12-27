/* Sofa Hockey: a table hockey game for two to four analog sticks, and a test
 * of what rollback has to keep in step: interrupts, DMA, RSP tasks, FPU, TLB.
 * Built with HEAVY it never idles, like the busiest commercial games. */
typedef unsigned char u8;
typedef signed char s8;
typedef unsigned short u16;
typedef short s16;
typedef unsigned int u32;
typedef int s32;
typedef unsigned long long u64;
typedef float f32;
typedef double f64;

#define REG(address) (*(volatile u32 *)(address))
#define PHYS(pointer) ((u32)(pointer) & 0x1fffffff)
#define UNCACHED(pointer) ((void *)((u32)(pointer) | 0x20000000))

#define SP_STATUS REG(0xa4040010)
#define MI_MODE REG(0xa4300000)
#define MI_INTR REG(0xa4300008)
#define MI_MASK REG(0xa430000c)
#define VI(n) REG(0xa4400000 + 4 * (n))
#define AI(n) REG(0xa4500000 + 4 * (n))
#define PI(n) REG(0xa4600000 + 4 * (n))
#define SI(n) REG(0xa4800000 + 4 * (n))
#define DMEM(offset) REG(0xa4000000 + (offset))

enum { WIDTH = 320, HEIGHT = 240, PLAYERS = 4 };
enum { AUDIO_CHUNK = 160, AUDIO_CHUNKS = 3, VOICES = 16 };

void idle_enable(void);
extern u8 idle_start[], idle_end[];
extern u8 overlay_a[], overlay_b[], overlay_end[];
void tlb_write(u32 index, u32 hi, u32 lo0, u32 lo1);

static volatile u32 vi_count, sp_done, dp_done, other_interrupts;

u32 on_exception(u32 cause, u32 epc)
{
	u32 pending = MI_INTR;

	if (cause & 0x7c) {
		/* A real exception: skip the instruction and leave a trace. */
		other_interrupts += 0x10000;
		return epc + 4;
	}
	if (pending & 1) {
		SP_STATUS = 8;
		sp_done++;
	}
	if (pending & 2)
		SI(6) = 0;
	if (pending & 4)
		AI(3) = 0;
	if (pending & 8) {
		VI(4) = 0;
		vi_count++;
	}
	if (pending & 16)
		PI(4) = 2;
	if (pending & 32) {
		MI_MODE = 0x800;
		dp_done++;
	}
	if (pending & ~41)
		other_interrupts++;
	if (epc >= (u32)idle_start && epc < (u32)idle_end)
		return (u32)idle_end;
	return epc;
}

static u32 disable_interrupts(void)
{
	u32 status;

	__asm__ volatile("mfc0 %0, $12; nop" : "=r"(status));
	__asm__ volatile("mtc0 %0, $12; nop; nop" : : "r"(status & ~1));
	return status;
}

static void enable_interrupts(void)
{
	u32 status;

	__asm__ volatile("mfc0 %0, $12; nop" : "=r"(status));
	__asm__ volatile("mtc0 %0, $12; nop; nop" : : "r"(status | 1));
}

static void wait_until(volatile u32 *counter, u32 value)
{
	for (;;) {
		disable_interrupts();
		if ((s32)(*counter - value) >= 0)
			break;
		idle_enable();
	}
	enable_interrupts();
}

/* The compiler may emit calls to these. */
void *memcpy(void *to, const void *from, u32 size)
{
	u8 *d = to;
	const u8 *s = from;
	while (size--)
		*d++ = *s++;
	return to;
}
void *memset(void *to, int value, u32 size)
{
	u8 *d = to;
	while (size--)
		*d++ = value;
	return to;
}

/* ---- controllers ---- */

struct pad {
	u16 buttons;
	s8 x, y;
};

static u32 si_block[16] __attribute__((aligned(64)));
static struct pad pads[PLAYERS];

static void si_dma(u32 reg)
{
	while (SI(6) & 3)
		;
	SI(0) = PHYS(si_block);
	SI(reg) = 0x1fc007c0;
	while (SI(6) & 3)
		;
}

static void read_pads(void)
{
	volatile u32 *block = UNCACHED(si_block);
	int i;

	for (i = 0; i < PLAYERS; i++) {
		block[i * 2] = 0xff010401;
		block[i * 2 + 1] = 0xffffffff;
	}
	block[8] = 0xfe000000;
	for (i = 9; i < 15; i++)
		block[i] = 0;
	block[15] = 1;
	si_dma(4);
	si_dma(1);
	for (i = 0; i < PLAYERS; i++) {
		u32 value = block[i * 2 + 1];
		pads[i].buttons = value >> 16;
		pads[i].x = value >> 8;
		pads[i].y = value;
	}
}

/* ---- maths ---- */

static u32 random_state = 0x2545f491;

static u32 random(void)
{
	random_state ^= random_state << 13;
	random_state ^= random_state >> 17;
	random_state ^= random_state << 5;
	return random_state;
}

static f32 root(f32 value)
{
	f32 result;
	__asm__("sqrt.s %0, %1" : "=f"(result) : "f"(value));
	return result;
}

static f32 sine(f32 x)
{
	const f32 tau = 6.2831853f;
	f32 x2;

	x -= (f32)(s32)(x / tau) * tau;
	if (x > 3.1415927f)
		x -= tau;
	if (x < -3.1415927f)
		x += tau;
	x2 = x * x;
	return x * (1 - x2 * (0.16666667f - x2 * (0.0083333f - x2 * (0.000198413f - x2 * 0.00000275573f))));
}

static f32 cosine(f32 x) { return sine(x + 1.5707963f); }

typedef f32 matrix[4][4];

static void multiply(matrix out, matrix a, matrix b)
{
	int i, j;

	for (i = 0; i < 4; i++)
		for (j = 0; j < 4; j++)
			out[i][j] = a[i][0] * b[0][j] + a[i][1] * b[1][j] +
			            a[i][2] * b[2][j] + a[i][3] * b[3][j];
}

static void to_fixed(s16 *out, matrix m)
{
	int i;

	for (i = 0; i < 16; i++) {
		s32 value = (s32)(m[i / 4][i % 4] * 65536.0f);
		out[i] = value >> 16;
		out[i + 16] = value;
	}
}

/* ---- the game ---- */

struct body {
	f32 x, z, vx, vz, radius;
};

static struct body mallets[PLAYERS];
static struct body puck;
static u32 score[2];
static u32 celebrate;
static u32 frame;

static const f32 HALF_X = 150, HALF_Z = 90, GOAL = 35;

static void face_off(void)
{
	puck.x = 0;
	puck.z = 0;
	puck.vx = (random() & 1) ? 2.0f : -2.0f;
	puck.vz = (f32)(random() & 255) / 128.0f - 1.0f;
}

static void reset_game(void)
{
	int i;

	for (i = 0; i < PLAYERS; i++) {
		mallets[i].x = (i & 1) ? 110 : -110;
		mallets[i].z = (i & 2) ? 45 : -20;
		mallets[i].radius = 14;
	}
	puck.radius = 9;
	face_off();
}

static f32 clamp(f32 value, f32 low, f32 high)
{
	return value < low ? low : value > high ? high : value;
}

static void hit(struct body *mallet)
{
	f32 dx = puck.x - mallet->x, dz = puck.z - mallet->z;
	f32 reach = puck.radius + mallet->radius;
	f32 square = dx * dx + dz * dz;
	f32 distance, speed;

	if (square >= reach * reach || square == 0)
		return;
	distance = root(square);
	dx /= distance;
	dz /= distance;
	puck.x = mallet->x + dx * reach;
	puck.z = mallet->z + dz * reach;
	speed = (puck.vx - mallet->vx) * dx + (puck.vz - mallet->vz) * dz;
	if (speed < 0) {
		puck.vx -= 1.9f * speed * dx;
		puck.vz -= 1.9f * speed * dz;
	}
}

static void step(void)
{
	int i, half;

	for (i = 0; i < PLAYERS; i++) {
		struct body *m = &mallets[i];
		f32 side = (i & 1) ? 1 : -1;
		f32 old_x = m->x, old_z = m->z;
		f32 pace = (pads[i].buttons & 0x8000) ? 0.09f : 0.055f;

		m->x = clamp(m->x + pads[i].x * pace, side < 0 ? -HALF_X + 14 : 14,
		             side < 0 ? -14 : HALF_X - 14);
		m->z = clamp(m->z - pads[i].y * pace, -HALF_Z + 14, HALF_Z - 14);
		m->vx = m->x - old_x;
		m->vz = m->z - old_z;
	}
	for (half = 0; half < 2; half++) {
		puck.x += puck.vx * 0.5f;
		puck.z += puck.vz * 0.5f;
		for (i = 0; i < PLAYERS; i++)
			hit(&mallets[i]);
		if (puck.z < -HALF_Z + 9 || puck.z > HALF_Z - 9) {
			puck.z = clamp(puck.z, -HALF_Z + 9, HALF_Z - 9);
			puck.vz = -puck.vz * 0.95f;
		}
		if (puck.x < -HALF_X + 9 || puck.x > HALF_X - 9) {
			if (puck.z > -GOAL && puck.z < GOAL) {
				score[puck.x < 0]++;
				celebrate = 45;
				face_off();
			} else {
				puck.x = clamp(puck.x, -HALF_X + 9, HALF_X - 9);
				puck.vx = -puck.vx * 0.95f;
			}
		}
	}
	puck.vx = clamp(puck.vx * 0.997f, -9, 9);
	puck.vz = clamp(puck.vz * 0.997f, -9, 9);
	if (celebrate)
		celebrate--;
}

/* ---- display list, in the F3DEX2 format ---- */

struct vertex {
	s16 x, y, z, flag, s, t;
	u8 r, g, b, a;
};

struct drawing {
	u32 list[4096];
	s16 matrices[32][32];
};

static u16 screens[2][WIDTH * HEIGHT] __attribute__((aligned(64)));
static u16 depth[WIDTH * HEIGHT] __attribute__((aligned(64)));
static struct drawing drawings[2] __attribute__((aligned(64)));
static struct vertex disc[34], floor[4], wall[8];
static u16 texture[32 * 32] __attribute__((aligned(16)));
static s16 viewport[8] __attribute__((aligned(16))) = {
	WIDTH * 2, HEIGHT * 2, 511, 0, WIDTH * 2, HEIGHT * 2, 511, 0};
/* The renderer picks the command set by the version text a microcode carries. */
static char gfx_name[2048] __attribute__((aligned(16))) =
	"\nRSP Gfx ucode F3DEX       fifo 2.08  written for this test\n";
static u8 gfx_code[4096] __attribute__((aligned(16)));

static u32 *list;
static s16 (*next_matrix)[32];

static void emit(u32 a, u32 b)
{
	*list++ = a;
	*list++ = b;
}

static void rectangle(int x0, int y0, int x1, int y1, u16 colour)
{
	emit(0xe7000000, 0);
	emit(0xf7000000, (u32)colour << 16 | colour);
	emit(0xf6000000 | (x1 - 1) << 14 | (y1 - 1) << 2, x0 << 14 | y0 << 2);
}

static void place(f32 x, f32 y, f32 z, f32 sx, f32 sy, f32 sz, f32 turn, matrix view)
{
	matrix model = {{cosine(turn) * sx, 0, -sine(turn) * sx, 0},
	                {0, sy, 0, 0},
	                {sine(turn) * sz, 0, cosine(turn) * sz, 0},
	                {x, y, z, 1}};
	matrix both;

	multiply(both, model, view);
	to_fixed(*next_matrix, both);
	/* Load, model view, no push. */
	emit(0xda380003, PHYS(*next_matrix));
	next_matrix++;
}

static void draw_disc(void)
{
	int i;

	emit(0x01000000 | 32 << 12 | 32 << 1, PHYS(disc));
	for (i = 0; i < 16; i++) {
		int next = (i + 1) & 15;
		/* Side of the cylinder, then its lid as a fan. */
		emit(0x06000000 | i * 2 << 16 | (i + 16) * 2 << 8 | next * 2,
		     next * 2 << 16 | (i + 16) * 2 << 8 | (next + 16) * 2);
		if (i > 0 && i < 15)
			emit(0x05000000 | 16 * 2 << 16 | (i + 16) * 2 << 8 | (next + 16) * 2, 0);
	}
}

static void tint_disc(void)
{
	int i;

	for (i = 0; i < 16; i++) {
		f32 angle = i * 0.39269908f;
		f32 light = 0.65f + 0.35f * cosine(angle - 0.8f);
		struct vertex *low = &disc[i], *high = &disc[i + 16];

		low->x = high->x = (s16)(cosine(angle) * 100);
		low->z = high->z = (s16)(sine(angle) * 100);
		low->y = 0;
		high->y = 100;
		low->r = low->g = low->b = (u8)(150 * light);
		high->r = high->g = high->b = (u8)(255 * light);
		low->a = high->a = 255;
	}
}

static const u8 segments[10] = {0x77, 0x24, 0x5d, 0x6d, 0x2e, 0x6b, 0x7b, 0x25, 0x7f, 0x6f};

static void digit(int value, int x, int y, u16 colour)
{
	u8 on = segments[value % 10];

	if (on & 1) rectangle(x, y, x + 14, y + 3, colour);
	if (on & 2) rectangle(x, y, x + 3, y + 13, colour);
	if (on & 4) rectangle(x + 11, y, x + 14, y + 13, colour);
	if (on & 8) rectangle(x, y + 11, x + 14, y + 14, colour);
	if (on & 16) rectangle(x, y + 12, x + 3, y + 25, colour);
	if (on & 32) rectangle(x + 11, y + 12, x + 14, y + 25, colour);
	if (on & 64) rectangle(x, y + 22, x + 14, y + 25, colour);
}

/* Vertex colours are fixed, so players are told apart by primitive colour. */
static const u32 colours[PLAYERS + 1] = {
	0xff5040ff, 0x4080ffff, 0xffc030ff, 0x40e090ff, 0xf0f0f0ff};

static void combine(u32 high, u32 low)
{
	emit(0xe7000000, 0);
	emit(0xfc000000 | high, low);
}

static void begin_task(u32 type, u32 code, u32 data, u32 list_start, u32 size)
{
	DMEM(0xfc0) = type;
	DMEM(0xfc4) = 0;
	DMEM(0xfc8) = PHYS(gfx_code);
	DMEM(0xfcc) = 0xd0;
	DMEM(0xfd0) = code;
	DMEM(0xfd4) = 0x1000;
	DMEM(0xfd8) = data;
	DMEM(0xfdc) = 0x800;
	DMEM(0xfe0) = 0;
	DMEM(0xfe4) = 0;
	DMEM(0xfe8) = 0;
	DMEM(0xfec) = 0;
	DMEM(0xff0) = list_start;
	DMEM(0xff4) = size;
	DMEM(0xff8) = 0;
	DMEM(0xffc) = 0;
	/* Clear halt and broke, interrupt on break. */
	SP_STATUS = 0x1 | 0x4 | 0x100;
}

static void draw(int target)
{
	struct drawing *d = &drawings[target];
	matrix projection = {{1.6f, 0, 0, 0}, {0, 2.13f, 0, 0}, {0, 0, -1.02f, -1}, {0, 0, -20.2f, 0}};
	f32 tilt = 0.95f, sway = sine(frame * 0.01f) * 0.06f;
	matrix pitch = {{1, 0, 0, 0},
	                {0, cosine(tilt), sine(tilt), 0},
	                {0, -sine(tilt), cosine(tilt), 0},
	                {0, 12, -285, 1}};
	matrix yaw = {{cosine(sway), 0, -sine(sway), 0}, {0, 1, 0, 0}, {sine(sway), 0, cosine(sway), 0}, {0, 0, 0, 1}};
	matrix view;
	int i;

	multiply(view, yaw, pitch);
	list = d->list;
	next_matrix = d->matrices;

	/* Clear depth, then colour, in fill mode. */
	emit(0xe7000000, 0);
	emit(0xed000000, WIDTH << 14 | HEIGHT << 2);
	emit(0xef300000, 0);
	emit(0xff100000 | (WIDTH - 1), PHYS(depth));
	emit(0xfe000000, PHYS(depth));
	rectangle(0, 0, WIDTH, HEIGHT, 0xfffc);
	emit(0xe7000000, 0);
	emit(0xff100000 | (WIDTH - 1), PHYS(screens[target]));
	rectangle(0, 0, WIDTH, HEIGHT, celebrate & 4 ? 0x39cf : 0x1085);

	/* Three dimensional part: smooth shaded, depth buffered, clipped. */
	emit(0xe7000000, 0);
	emit(0xef082c30, 0x00552078);
	emit(0xdc080008, PHYS(viewport));
	to_fixed(*next_matrix, projection);
	emit(0xda380007, PHYS(*next_matrix));
	next_matrix++;
	emit(0xd9000000, 0x00a00005);

	/* The rink, textured: TEXEL0 * SHADE. */
	combine(1 << 20 | 4 << 15 | 7 << 12 | 7 << 9 | 1 << 5 | 4,
	        15u << 28 | 15 << 24 | 7 << 21 | 7 << 18 | 7 << 15 | 7 << 12 | 4 << 9 | 7 << 6 | 7 << 3 | 4);
	emit(0xfd100000, PHYS(texture));
	emit(0xf5100000, 7 << 24);
	emit(0xe6000000, 0);
	emit(0xf3000000, 7 << 24 | 1023 << 12 | 256);
	emit(0xe7000000, 0);
	emit(0xf5101000, 5 << 14 | 5 << 4);
	emit(0xf2000000, 31 << 14 | 31 << 2);
	emit(0xd7000002, 0xffffffff);
	place(0, 0, 0, 1, 1, 1, 0, view);
	emit(0x01000000 | 4 << 12 | 4 << 1, PHYS(floor));
	emit(0x06000204, 0x00020406);
	emit(0xd7000000, 0);

	/* Walls: SHADE alone. */
	combine(0xffffff, 0xfffe793c);
	emit(0x01000000 | 8 << 12 | 8 << 1, PHYS(wall));
	for (i = 0; i < 4; i++) {
		int a = i * 2, b = (i * 2 + 2) & 7;
		emit(0x06000000 | a * 2 << 16 | (a + 1) * 2 << 8 | b * 2,
		     b * 2 << 16 | (a + 1) * 2 << 8 | (b + 1) * 2);
	}

	/* Mallets and puck: PRIMITIVE * SHADE. */
	combine(3 << 20 | 4 << 15 | 7 << 12 | 7 << 9 | 3 << 5 | 4,
	        15u << 28 | 15 << 24 | 7 << 21 | 7 << 18 | 7 << 15 | 7 << 12 | 4 << 9 | 7 << 6 | 7 << 3 | 4);
	for (i = 0; i <= PLAYERS; i++) {
		struct body *b = i < PLAYERS ? &mallets[i] : &puck;

		emit(0xe7000000, 0);
		emit(0xfa000000, colours[i]);
		place(b->x, 0, b->z, b->radius / 100, i < PLAYERS ? 0.16f : 0.06f, b->radius / 100,
		      frame * 0.05f, view);
		draw_disc();
	}

	emit(0xe7000000, 0);
	emit(0xef300000, 0);
	digit(score[0] / 10, 20, 12, 0xfa85);
	digit(score[0], 38, 12, 0xfa85);
	digit(score[1] / 10, 268, 12, 0x441f);
	digit(score[1], 286, 12, 0x441f);
	emit(0xe9000000, 0);
	emit(0xdf000000, 0);
	begin_task(1, PHYS(gfx_code), PHYS(gfx_name), PHYS(d->list), (u32)list - (u32)d->list);
}

/* ---- sound: a 16 voice command list, as games' audio libraries build ---- */

static u32 audio_list[2][2048] __attribute__((aligned(16)));
static u32 audio_ucode[512] __attribute__((aligned(16)));
static s16 samples[3][AUDIO_CHUNK * AUDIO_CHUNKS * 2 + 16] __attribute__((aligned(16)));
static u8 waves[4][9 * 16] __attribute__((aligned(16)));
static s16 codebook[8 * 8 * 2] __attribute__((aligned(16)));
static u8 voice_state[VOICES][3][80] __attribute__((aligned(16)));
static u32 voice_position[VOICES];

static void prepare_sound(void)
{
	int wave, block, i;

	audio_ucode[0] = 1;
	audio_ucode[0x30 / 4] = 0xf0000f00;
	audio_ucode[0x28 / 4] = 0x1e24138c;
	for (i = 0; i < 8; i++)
		codebook[8 + 8 + i] = 0;
	for (wave = 0; wave < 4; wave++)
		for (block = 0; block < 16; block++) {
			u8 *out = waves[wave] + block * 9;
			/* Scale 9, predictor 0; square waves of four pitches. */
			out[0] = 0x90;
			for (i = 0; i < 8; i++)
				out[i + 1] = ((block * 8 + i) >> wave) & 4 ? 0x33 : 0xdd;
		}
}

/* RSP memory: input at 0, decoded 0x0a0, resampled 0x240, left 0x440,
 * right 0x580, and the two effect channels at 0x6c0 and 0x800. */
static void play_sound(void)
{
	static const u16 pitches[8] = {0x2000, 0x2400, 0x2860, 0x2ab0, 0x3000, 0x35d0, 0x3c80, 0x4000};
	u32 *start = audio_list[frame & 1];
	s16 *out = samples[frame % 3];
	int chunk, voice;

	list = start;
	for (chunk = 0; chunk < AUDIO_CHUNKS; chunk++) {
		emit(0x02000440, 0x500);
		for (voice = 0; voice < VOICES; voice++) {
			u32 init = frame == 0 && chunk == 0;
			u32 volume = 700 + (celebrate ? (voice & 3) * 300 : 0);
			u32 pitch = pitches[(voice * 3 + (frame >> 5)) & 7] >> (voice & 1);

			emit(0x0b000020, PHYS(codebook));
			emit(0x08000000 | 0x000, 0x0000 << 16 | 108);
			emit(0x04000000, PHYS(waves[voice & 3] + voice_position[voice] * 9));
			emit(0x08000000 | 0x000, 0x00a0 << 16 | (AUDIO_CHUNK * 2 + 32));
			emit(0x01000000 | init << 16, PHYS(voice_state[voice][0]));
			emit(0x08000000 | 0x0c0, 0x0240 << 16 | AUDIO_CHUNK * 2);
			emit(0x05000000 | init << 16 | pitch, PHYS(voice_state[voice][1]));
			voice_position[voice] = (voice_position[voice] + 4) & 7;
			emit(0x09060000 | volume, 0);
			emit(0x09040000 | (volume + 200), 0);
			emit(0x09020000 | volume, 0x00010000);
			emit(0x09000000 | volume, 0x00010000);
			emit(0x09080000 | 0x7fff, 0x2000);
			emit(0x08000000 | 0x240, 0x0440 << 16 | AUDIO_CHUNK * 2);
			emit(0x08080000 | 0x580, 0x06c0 << 16 | 0x800);
			emit(0x03080000 | init << 16, PHYS(voice_state[voice][2]));
		}
		emit(0x08000000, 0x0000 << 16 | AUDIO_CHUNK * 2);
		emit(0x0d000000, 0x0440 << 16 | 0x580);
		emit(0x08000000, 0x0000 << 16 | AUDIO_CHUNK * 4);
		emit(0x06000000, PHYS(out + chunk * AUDIO_CHUNK * 2));
	}
	begin_task(2, PHYS(gfx_code), PHYS(audio_ucode), PHYS(start), (u32)list - (u32)start);
}

/* ---- the busy build ---- */

#ifdef HEAVY
static u32 field[65536] __attribute__((aligned(4096)));
static f32 cloud[1024][4];
static u32 overlay_room[32] __attribute__((aligned(64)));
static f64 invariant = 1.0;
static u32 not_a_number[8];

static u32 __attribute__((noinline, aligned(4096), section(".text.mapped"))) mapped_code(u32 *data, u32 seed)
{
	u32 i;

	for (i = 0; i < 64; i++)
		seed = (seed ^ data[(seed + i * 33) & 1023]) * 0x01000193u;
	return seed;
}

static void load_overlay(const u8 *from)
{
	while (PI(4) & 3)
		;
	PI(0) = PHYS(overlay_room);
	PI(1) = 0x10001000 + ((u32)from - 0x80000400);
	PI(3) = 63;
	while (PI(4) & 3)
		;
	__asm__ volatile("cache 0x10, 0(%0); cache 0x10, 32(%0)" : : "r"(overlay_room));
}

/* One helping of work: integers, floats, memory, mapped pages, fresh code. */
static void churn(void)
{
	/* Two data pages, or one data page and the page of mapped_code. */
	const u32 base = 0x00400000;
	u32 page = PHYS(field) + ((random() & 31) << 12);
	u32 code = PHYS(mapped_code);
	u32 mix = random();
	f32 sum = 0;
	int i;

	tlb_write(3, base, page >> 6 | 7, (page + 4096) >> 6 | 7);
	tlb_write(4, base + 0x2000, (code & ~4095) >> 6 | 7, page >> 6 | 7);
	mix = ((u32 (*)(u32 *, u32))(base + 0x2000 + (code & 4095)))((u32 *)base, mix);
	for (i = 0; i < 256; i++) {
		u32 *cell = (u32 *)base + ((mix >> 5) & 2047);
		mix = mix * 0x41c64e6d + 0x3039 + *cell;
		if (mix & 0x800)
			*cell = mix;
		else
			mix ^= mix >> 9;
	}
	load_overlay(mix & 1 ? overlay_a : overlay_b);
	mix = ((u32 (*)(u32))overlay_room)(mix);
	for (i = 0; i < 1024; i += 8) {
		f32 *p = cloud[(mix + i) & 1023];
		f32 length = root(p[0] * p[0] + p[1] * p[1] + p[2] * p[2] + 1.0f);
		p[0] = p[0] * 0.99f + p[1] / length;
		p[1] = p[1] * 0.99f + p[2] / length;
		p[2] = p[2] * 0.99f - p[0] / length + (f32)(s32)(mix & 15);
		sum += p[0];
	}
	invariant = invariant * 1.0000001 + (f64)sum * 1e-9;
	((f32 *)field)[mix & 65535] = sum;
	/* What a WebAssembly engine leaves open: the bits of a NaN. */
	{
		volatile f32 zero = 0;
		volatile f32 *out = (f32 *)not_a_number;
		out[0] = zero / zero;
		out[1] = -out[0] + sum;
		out[2] = (f32)((f64)out[0] * invariant);
		out[3] = root(-1.0f - zero);
	}
}
#endif

/* ---- start ---- */

static void prepare_drawing(void)
{
	int i, x, y;
	static const s16 corners[4][2] = {{-150, -90}, {150, -90}, {-150, 90}, {150, 90}};
	static const u8 around[4] = {0, 1, 3, 2};

	tint_disc();
	for (i = 0; i < 4; i++) {
		floor[i].x = corners[i][0];
		floor[i].z = corners[i][1];
		floor[i].s = (corners[i][0] + 150) * 32;
		floor[i].t = (corners[i][1] + 90) * 32;
		floor[i].r = floor[i].g = 225;
		floor[i].b = floor[i].a = 255;
	}
	for (i = 0; i < 8; i++) {
		const s16 *corner = corners[around[i >> 1]];
		wall[i].x = corner[0];
		wall[i].z = corner[1];
		wall[i].y = (i & 1) ? 14 : 0;
		wall[i].r = (i & 1) ? 230 : 90;
		wall[i].g = (i & 1) ? 160 : 60;
		wall[i].b = (i & 1) ? 90 : 40;
		wall[i].a = 255;
	}
	for (y = 0; y < 32; y++)
		for (x = 0; x < 32; x++)
			texture[y * 32 + x] = (x == 0 || y == 0) ? 0x9e7f : ((x ^ y) & 8) ? 0xe73f : 0xffff;
}

static void start_video(void)
{
	static const u32 mode[14] = {0x320e, 0, WIDTH, 2, 0, 0x03e52239, 525, 0x0c15,
	                             0x0c150c15, 0x006c02ec, 0x002501ff, 0x000e0204, 0x200, 0x400};
	int i;

	VI(1) = PHYS(screens[0]);
	for (i = 0; i < 14; i++)
		if (i != 1 && i != 4)
			VI(i) = mode[i];
}

int main(void)
{
	u32 seen, tasks = 0;

	/* FPU registers on, 32 bit float registers in pairs, RCP interrupts. */
	__asm__ volatile("mtc0 %0, $12; nop; nop" : : "r"(0x20000400));
	__asm__ volatile("ctc1 %0, $31" : : "r"(0x01000000));
	prepare_drawing();
	prepare_sound();
	reset_game();
	start_video();
	AI(4) = 1519;
	AI(5) = 15;
	AI(2) = 1;
	MI_MASK = 0xaaa;
	enable_interrupts();
	seen = vi_count;

	for (;;) {
		int target = frame & 1;

#ifdef HEAVY
		/* Thirty frames a second, and every spare instruction is used. */
		while ((s32)(vi_count - seen) < 2)
			churn();
#else
		wait_until(&vi_count, seen + 1);
#endif
		seen = vi_count;
		VI(1) = PHYS(screens[target ^ 1]);
		read_pads();
		step();
		draw(target);
		wait_until(&sp_done, ++tasks);
		wait_until(&dp_done, frame + 1);
		play_sound();
		wait_until(&sp_done, ++tasks);
		if (!(AI(3) & 0x80000000)) {
			AI(0) = PHYS(samples[frame % 3]);
			AI(1) = AUDIO_CHUNK * AUDIO_CHUNKS * 4;
		}
		frame++;
	}
}
