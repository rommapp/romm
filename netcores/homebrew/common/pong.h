/* The rules of Sofa Pong in C, for the consoles beyond the 6502 family. */
#ifndef SOFA_PONG_H
#define SOFA_PONG_H

typedef unsigned char u8;
typedef unsigned short u16;
typedef signed char s8;

#define PAD_FAST 0x80
#define PAD_UP 0x08
#define PAD_DOWN 0x04

#define PADDLE_H 32
#define TOP 24
#define P1_X 16

/* The including file sets BOTTOM and P2_X for its screen. */

static u8 pad[2];
static u8 paddle_y[2];
static u8 score[2];
static int ball_x, ball_y;
static s8 vel_x, vel_y;
static u8 serve;
static u8 frame;
/* Set for one frame when the ball is hit. */
static u8 hit;

static void new_ball(void)
{
	ball_x = (P1_X + P2_X) / 2;
	ball_y = (TOP + BOTTOM) / 2;
	serve = 40;
}

static void pong_start(void)
{
	paddle_y[0] = paddle_y[1] = 104;
	score[0] = score[1] = 0;
	vel_x = vel_y = 1;
	frame = hit = 0;
	new_ball();
}

static void deflect(u8 player)
{
	int spot = ball_y + 4 - paddle_y[player];
	s8 speed = vel_x < 0 ? -vel_x : vel_x;

	if (spot < -4 || spot > PADDLE_H + 4)
		return;
	if (speed < 4)
		speed++;
	vel_x = player ? -speed : speed;
	if (spot < 12)
		vel_y = -2;
	else if (spot > 20)
		vel_y = 2;
	hit = 1;
}

static void point(u8 player)
{
	if (++score[player] == 10)
		score[0] = score[1] = 0;
	vel_x = player ? -1 : 1;
	/* The serve angle depends on when it happened. */
	vel_y = frame & 1 ? -1 : 1;
	new_ball();
}

static void pong_update(void)
{
	u8 p;

	frame++;
	hit = 0;
	for (p = 0; p < 2; p++) {
		u8 step = pad[p] & PAD_FAST ? 4 : 2;
		if (pad[p] & PAD_UP)
			paddle_y[p] = paddle_y[p] < TOP + step ? TOP : paddle_y[p] - step;
		if (pad[p] & PAD_DOWN)
			paddle_y[p] = paddle_y[p] + step > BOTTOM - PADDLE_H
			                      ? BOTTOM - PADDLE_H
			                      : paddle_y[p] + step;
	}
	if (serve) {
		serve--;
		return;
	}
	ball_x += vel_x;
	ball_y += vel_y;
	if (ball_y < TOP) {
		ball_y = TOP;
		vel_y = -vel_y;
	}
	if (ball_y > BOTTOM - 8) {
		ball_y = BOTTOM - 8;
		vel_y = -vel_y;
	}
	if (vel_x < 0) {
		if (ball_x < P1_X - 4)
			point(1);
		else if (ball_x < P1_X + 8)
			deflect(0);
	} else {
		if (ball_x > P2_X + 4)
			point(0);
		else if (ball_x > P2_X - 8)
			deflect(1);
	}
}

/* One-bit 8x8 tiles: the digits, a wall, the net, a paddle, the ball. */
static const u8 glyphs[15][8] = {
	{0x7E, 0x66, 0x66, 0x66, 0x66, 0x66, 0x7E, 0x00},
	{0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0x00},
	{0x7E, 0x06, 0x06, 0x7E, 0x60, 0x60, 0x7E, 0x00},
	{0x7E, 0x06, 0x06, 0x3E, 0x06, 0x06, 0x7E, 0x00},
	{0x66, 0x66, 0x66, 0x7E, 0x06, 0x06, 0x06, 0x00},
	{0x7E, 0x60, 0x60, 0x7E, 0x06, 0x06, 0x7E, 0x00},
	{0x7E, 0x60, 0x60, 0x7E, 0x66, 0x66, 0x7E, 0x00},
	{0x7E, 0x06, 0x0C, 0x18, 0x18, 0x18, 0x18, 0x00},
	{0x7E, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x7E, 0x00},
	{0x7E, 0x66, 0x66, 0x7E, 0x06, 0x06, 0x7E, 0x00},
	{0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00},
	{0x18, 0x18, 0x18, 0x18, 0x00, 0x00, 0x00, 0x00},
	{0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF},
	{0x3C, 0x7E, 0xFF, 0xFF, 0xFF, 0xFF, 0x7E, 0x3C},
	{0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00},
};
#define TILE_WALL 10
#define TILE_NET 11
#define TILE_PADDLE 12
#define TILE_BALL 13
#define TILE_BLANK 14

#endif
