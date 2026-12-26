/* Two Game Boys on one link cable, as a single libretro core.
 *
 * Both run on one timeline in ticks of 8 MiHz, the CPU clock at double speed.
 * Whichever is behind runs next, and a machine stops on every write to SC, so
 * a transfer starts with the other machine close to the same moment. */
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include <gambatte.h>
#include <libretro.h>

#include "blipper.h"
#include "gambatte_log.h"
#include "netcore.h"

namespace {

constexpr int MACHINES = 2;
constexpr unsigned WIDTH = 160;
constexpr unsigned HEIGHT = 144;
constexpr double CPU_CLOCK = 4194304;
constexpr double CYCLES_PER_FRAME = 70224;

constexpr int64_t TICKS_PER_SECOND = 8388608;
constexpr int64_t TICKS_PER_FRAME = 140448;
constexpr int64_t TICKS_PER_SAMPLE = 4;
/* How far a machine may run ahead while nothing is on the cable. */
constexpr int64_t LOOKAHEAD = 4096;
/* Two consoles are never switched on together. Without this, equal inputs
 * would leave both machines equal, and a game could never pick a master. */
constexpr int64_t POWER_ON_GAP = 41234;

constexpr unsigned SOUND_ROOM = 2064 * 2;
constexpr unsigned DECIMATION = 64;
constexpr unsigned BLIP_ROOM = 1536;

constexpr uint8_t SC_START = 0x80;
constexpr uint8_t SC_INTERNAL = 0x01;

/* What a clocked machine has been sent. */
enum Inbound : uint8_t { NOTHING, WAITING, SHIFTING };

struct Port {
	/* Since the start of the frame. */
	int64_t now;
	/* When the inbound byte is in; the sender may have moved on by then. */
	int64_t inbound_end;
	uint8_t sb, sc;
	uint8_t inbound;
	uint8_t data;
	uint8_t fast;
	uint8_t pad[3];
};

/* The byte the machine with the clock is shifting out. */
struct Transfer {
	int64_t start, end;
	uint8_t open, answered;
	uint8_t master;
	uint8_t data, reply;
	uint8_t fast;
	uint8_t pad[2];
};

/* All that a state holds besides the two machines. */
struct Cable {
	int64_t epoch;
	int64_t frame;
	Port port[MACHINES];
	Transfer transfer;
};

Cable cable;
int view;

bool armed(int machine)
{
	const Port &port = cable.port[machine];
	return (port.sc & (SC_START | SC_INTERNAL)) == SC_START &&
	       port.inbound == NOTHING;
}

/* One end of the cable, called by gambatte while its machine runs. */
class End : public gambatte::SerialIO {
public:
	void begin(int index)
	{
		self = index;
		running = true;
		anchored = false;
	}
	void stop() { running = false; }

	void tick(unsigned long cc, bool double_speed, unsigned char sb,
	          unsigned char sc) override
	{
		if (!running)
			return;
		note(cc, double_speed);
		Port &port = cable.port[self];
		port.sb = sb;
		port.sc = sc;
		if (!(sc & SC_START))
			port.inbound = NOTHING;
	}

	bool check(unsigned char, unsigned char &in, bool &fast) override
	{
		Port &port = cable.port[self];
		if (!running || port.inbound != WAITING)
			return false;
		port.inbound = SHIFTING;
		in = port.data;
		fast = port.fast;
		return true;
	}

	unsigned long remaining(bool double_speed) override
	{
		int64_t left = cable.port[self].inbound_end - cable.port[self].now;
		if (left < 2)
			left = 2;
		return static_cast<unsigned long>(double_speed ? left : left >> 1);
	}

	unsigned char send(unsigned char, bool) override { return 0xff; }

	unsigned char drive(unsigned long cc, unsigned long end,
	                    bool double_speed, unsigned char data,
	                    bool fast) override
	{
		if (!running)
			return 0xff;
		note(cc, double_speed);
		Transfer &transfer = cable.transfer;
		/* With a clock at both ends, each reads an open line. */
		if (transfer.open && transfer.master != self)
			return 0xff;
		std::memset(&transfer, 0, sizeof(transfer));
		transfer.start = cable.port[self].now;
		transfer.end = transfer.start +
		               (static_cast<int64_t>(end - cc) << !double_speed);
		transfer.open = 1;
		transfer.master = self;
		transfer.data = data;
		transfer.fast = fast;
		return 0xff;
	}

	bool incoming(unsigned long, bool, unsigned char &in) override
	{
		const Transfer &transfer = cable.transfer;
		if (!transfer.answered || transfer.master != self)
			return false;
		in = transfer.reply;
		return true;
	}

	bool yield() override { return running; }

private:
	int self = 0;
	bool running = false;
	bool anchored = false;
	unsigned long last = 0;

	void note(unsigned long cc, bool double_speed)
	{
		/* The counter is rebased between runs, never during one. */
		if (anchored)
			cable.port[self].now += static_cast<int64_t>(cc - last)
			                        << !double_speed;
		anchored = true;
		last = cc;
	}
};

class Pad : public gambatte::InputGetter {
public:
	unsigned held = 0;
	unsigned operator()() override { return held; }
};

struct Machine {
	gambatte::GB gb;
	End end;
	Pad pad;
	size_t state_size = 0;
	bool loaded = false;
};

Machine *machines;
bool started;

gambatte::video_pixel_t drawing[WIDTH * HEIGHT];
gambatte::video_pixel_t picture[WIDTH * HEIGHT];
gambatte::uint_least32_t sound[SOUND_ROOM];
int16_t heard[BLIP_ROOM * 2];
blipper_t *blip[2];

retro_video_refresh_t video_cb;
retro_audio_sample_batch_t audio_cb;
retro_input_poll_t poll_cb;
retro_input_state_t input_cb;

void log_line(enum retro_log_level level, const char *format, ...)
{
	va_list args;

	if (level < RETRO_LOG_WARN)
		return;
	va_start(args, format);
	std::vfprintf(stderr, format, args);
	va_end(args);
}

bool no_bootloader(void *, bool, uint8_t *, uint32_t) { return false; }

Machine &machine_at(int machine) { return machines[machine & 1]; }

void create()
{
	if (machines)
		return;
	gambatte_log_set_cb(log_line);
	machines = new Machine[MACHINES];
	for (int i = 0; i < MACHINES; i++) {
		Machine &m = machines[i];
		m.gb.setInputGetter(&m.pad);
		m.gb.setSerialIO(&m.end);
		m.gb.setBootloaderGetter(no_bootloader);
	}
	for (blipper_t *&side : blip)
		side = blipper_new(32, 0.85, 6.5, DECIMATION, BLIP_ROOM, nullptr);
}

bool insert(int machine, const void *data, size_t size)
{
	Machine &m = machine_at(machine);
	if (size < 0x4000 || m.gb.load(data, static_cast<unsigned>(size)) != 0)
		return false;
	/* Raw colours, as the plain core gives without options. */
	m.gb.setColorCorrection(false);
	m.loaded = true;
	return true;
}

/* Joins the clocked machine to an open transfer once it has got that far. */
void settle()
{
	Transfer &transfer = cable.transfer;
	if (!transfer.open)
		return;
	const uint8_t clocking = SC_START | SC_INTERNAL;
	if ((cable.port[transfer.master].sc & clocking) != clocking) {
		transfer.open = 0;
		return;
	}
	int other = 1 - transfer.master;
	Port &port = cable.port[other];
	if (transfer.answered || !armed(other) || port.now < transfer.start ||
	    port.now >= transfer.end)
		return;
	port.inbound = WAITING;
	port.inbound_end = transfer.end;
	port.data = transfer.data;
	port.fast = transfer.fast;
	transfer.reply = port.sb;
	transfer.answered = 1;
}

int next_machine()
{
	int64_t lead = cable.port[0].now - cable.port[1].now;
	if (lead == 0)
		return armed(0) && !armed(1);
	return lead > 0;
}

int64_t limit_for(int machine)
{
	const Transfer &transfer = cable.transfer;
	const Port &self = cable.port[machine];
	const Port &other = cable.port[1 - machine];
	int64_t limit = other.now + LOOKAHEAD;

	/* A waiting machine must not outrun the one that may clock it. */
	if (armed(machine) && !armed(1 - machine) && other.now > self.now)
		limit = other.now;
	if (transfer.open && !transfer.answered) {
		if (transfer.master != machine && self.now < transfer.start)
			limit = transfer.start;
		else
			limit = other.now + (transfer.end - transfer.start) / 8;
	}
	return limit < TICKS_PER_FRAME ? limit : TICKS_PER_FRAME;
}

/* In 32-bit colour gambatte leaves a Game Boy Color's channels at 5 bits. */
void widen()
{
	for (gambatte::video_pixel_t &pixel : picture)
		pixel = pixel << 3 | (pixel >> 2 & 0x070707);
}

void hear(unsigned samples)
{
	const int16_t *raw = reinterpret_cast<const int16_t *>(sound);
	blipper_push_samples(blip[0], raw, samples, 2);
	blipper_push_samples(blip[1], raw + 1, samples, 2);
	unsigned ready = blipper_read_avail(blip[0]);
	if (!ready)
		return;
	blipper_read(blip[0], heard, ready, 2);
	blipper_read(blip[1], heard + 1, ready, 2);
	audio_cb(heard, ready);
}

void run_machine(int machine, int64_t limit, bool show)
{
	Machine &m = machines[machine];
	bool viewed = machine == view;
	int64_t ticks = limit - cable.port[machine].now;
	unsigned samples = static_cast<unsigned>(
		(ticks + TICKS_PER_SAMPLE - 1) / TICKS_PER_SAMPLE);

	m.end.begin(machine);
	long blit = m.gb.runFor(viewed ? drawing : nullptr, WIDTH, sound,
	                        SOUND_ROOM, samples);
	m.end.stop();
	if (!viewed)
		return;
	if (blit != -1) {
		std::memcpy(picture, drawing, sizeof(picture));
		if (m.gb.isCgb())
			widen();
	}
	if (show)
		hear(samples);
}

unsigned buttons(unsigned port)
{
	static const struct {
		uint8_t retro;
		uint8_t gb;
	} MAP[] = {
		{RETRO_DEVICE_ID_JOYPAD_A, gambatte::InputGetter::A},
		{RETRO_DEVICE_ID_JOYPAD_B, gambatte::InputGetter::B},
		{RETRO_DEVICE_ID_JOYPAD_SELECT, gambatte::InputGetter::SELECT},
		{RETRO_DEVICE_ID_JOYPAD_START, gambatte::InputGetter::START},
		{RETRO_DEVICE_ID_JOYPAD_RIGHT, gambatte::InputGetter::RIGHT},
		{RETRO_DEVICE_ID_JOYPAD_LEFT, gambatte::InputGetter::LEFT},
		{RETRO_DEVICE_ID_JOYPAD_UP, gambatte::InputGetter::UP},
		{RETRO_DEVICE_ID_JOYPAD_DOWN, gambatte::InputGetter::DOWN},
	};
	const unsigned leftright =
		gambatte::InputGetter::LEFT | gambatte::InputGetter::RIGHT;
	const unsigned updown =
		gambatte::InputGetter::UP | gambatte::InputGetter::DOWN;
	unsigned held = 0;

	for (const auto &button : MAP)
		if (input_cb(port, RETRO_DEVICE_JOYPAD, 0, button.retro))
			held |= button.gb;
	/* A real pad cannot press both ways, and some games crash if it does. */
	if ((held & leftright) == leftright)
		held &= ~leftright;
	if ((held & updown) == updown)
		held &= ~updown;
	return held;
}

/* A clock saved in the future would make gambatte count for minutes. */
void start_clocks()
{
	for (int i = 0; i < MACHINES; i++) {
		uint64_t *base = static_cast<uint64_t *>(machines[i].gb.rtcdata_ptr());
		if (base && *base > static_cast<uint64_t>(cable.epoch))
			*base = cable.epoch;
	}
	started = true;
}

size_t padded(size_t size) { return (size + 7) & ~static_cast<size_t>(7); }

} // namespace

/* The cartridge code asks for rumble; a linked machine has none. */
void cartridge_set_rumble(unsigned) {}

extern "C" {

/* The date both clocks start from; peers must agree on it before loading. */
NC_EXPORT void nc_link_set_clock(double unix_seconds)
{
	nc_clock = static_cast<time_t>(unix_seconds);
}

/* Puts a game in one machine, before nc_load_game. Takes ownership of `data`. */
NC_EXPORT int nc_link_insert(int machine, uint8_t *data, size_t size)
{
	create();
	bool ok = insert(machine, data, size);
	std::free(data);
	return ok;
}

/* Chooses the machine that is seen and heard. Emulates the same either way. */
NC_EXPORT void nc_link_view(int machine)
{
	view = machine & 1;
	for (blipper_t *side : blip)
		if (side)
			blipper_reset(side);
}

NC_EXPORT uint8_t *nc_link_sram(int machine)
{
	return static_cast<uint8_t *>(machine_at(machine).gb.savedata_ptr());
}

NC_EXPORT size_t nc_link_sram_size(int machine)
{
	return machine_at(machine).gb.savedata_size();
}

/* The cartridge clock as gambatte's .rtc file holds it, null without one. */
NC_EXPORT uint8_t *nc_link_rtc(int machine)
{
	return static_cast<uint8_t *>(machine_at(machine).gb.rtcdata_ptr());
}

NC_EXPORT size_t nc_link_rtc_size(int machine)
{
	return machine_at(machine).gb.rtcdata_size();
}

void retro_set_environment(retro_environment_t callback)
{
	enum retro_pixel_format format = RETRO_PIXEL_FORMAT_XRGB8888;
	callback(RETRO_ENVIRONMENT_SET_PIXEL_FORMAT, &format);
}
void retro_set_video_refresh(retro_video_refresh_t callback) { video_cb = callback; }
void retro_set_audio_sample(retro_audio_sample_t) {}
void retro_set_audio_sample_batch(retro_audio_sample_batch_t callback) { audio_cb = callback; }
void retro_set_input_poll(retro_input_poll_t callback) { poll_cb = callback; }
void retro_set_input_state(retro_input_state_t callback) { input_cb = callback; }
void retro_set_controller_port_device(unsigned, unsigned) {}

void retro_init(void) { create(); }
void retro_deinit(void) {}
unsigned retro_api_version(void) { return RETRO_API_VERSION; }

void retro_get_system_info(struct retro_system_info *info)
{
	std::memset(info, 0, sizeof(*info));
	info->library_name = "gambatte link";
	info->library_version = "1";
	info->valid_extensions = "gb|gbc|dmg";
}

void retro_get_system_av_info(struct retro_system_av_info *info)
{
	std::memset(info, 0, sizeof(*info));
	info->geometry.base_width = info->geometry.max_width = WIDTH;
	info->geometry.base_height = info->geometry.max_height = HEIGHT;
	info->geometry.aspect_ratio = static_cast<float>(WIDTH) / HEIGHT;
	info->timing.fps = CPU_CLOCK / CYCLES_PER_FRAME;
	info->timing.sample_rate = CPU_CLOCK / 2 / DECIMATION;
}

/* Fills every machine nc_link_insert left empty. */
bool retro_load_game(const struct retro_game_info *game)
{
	for (int i = 0; i < MACHINES; i++) {
		Machine &m = machines[i];
		if (!m.loaded && !insert(i, game->data, game->size))
			return false;
		m.state_size = m.gb.stateSize();
	}
	std::memset(&cable, 0, sizeof(cable));
	cable.epoch = nc_clock;
	cable.port[1].now = POWER_ON_GAP;
	started = false;
	return true;
}
bool retro_load_game_special(unsigned, const struct retro_game_info *, size_t) { return false; }
void retro_unload_game(void) {}
unsigned retro_get_region(void) { return RETRO_REGION_NTSC; }

void retro_reset(void)
{
	for (int i = 0; i < MACHINES; i++) {
		machines[i].gb.reset();
		cable.port[i].inbound = NOTHING;
		cable.port[i].sc = 0;
	}
	cable.transfer.open = 0;
}

void retro_run(void)
{
	bool show = !nc_muted();

	if (!started)
		start_clocks();
	poll_cb();
	for (int i = 0; i < MACHINES; i++)
		machines[i].pad.held = buttons(i);
	/* The cartridge clocks advance with the game, never with the wall. */
	nc_clock = static_cast<time_t>(
		cable.epoch + cable.frame * TICKS_PER_FRAME / TICKS_PER_SECOND);

	while (cable.port[0].now < TICKS_PER_FRAME ||
	       cable.port[1].now < TICKS_PER_FRAME) {
		int machine = next_machine();
		run_machine(machine, limit_for(machine), show);
		settle();
	}

	for (Port &port : cable.port) {
		port.now -= TICKS_PER_FRAME;
		port.inbound_end -= TICKS_PER_FRAME;
		if (port.inbound == NOTHING)
			port.inbound_end = 0;
	}
	cable.transfer.start -= TICKS_PER_FRAME;
	cable.transfer.end -= TICKS_PER_FRAME;
	if (!cable.transfer.open)
		std::memset(&cable.transfer, 0, sizeof(cable.transfer));
	cable.frame++;
	video_cb(picture, WIDTH, HEIGHT, WIDTH * sizeof(picture[0]));
}

size_t retro_serialize_size(void)
{
	return sizeof(cable) + padded(machines[0].state_size) +
	       padded(machines[1].state_size);
}

bool retro_serialize(void *data, size_t size)
{
	uint8_t *out = static_cast<uint8_t *>(data);

	if (size < retro_serialize_size())
		return false;
	std::memcpy(out, &cable, sizeof(cable));
	out += sizeof(cable);
	for (int i = 0; i < MACHINES; i++) {
		Machine &m = machines[i];
		m.gb.saveState(out);
		std::memset(out + m.state_size, 0, padded(m.state_size) - m.state_size);
		out += padded(m.state_size);
	}
	return true;
}

bool retro_unserialize(const void *data, size_t size)
{
	const uint8_t *in = static_cast<const uint8_t *>(data);

	if (size < retro_serialize_size())
		return false;
	std::memcpy(&cable, in, sizeof(cable));
	in += sizeof(cable);
	for (int i = 0; i < MACHINES; i++) {
		if (!machines[i].gb.loadState(in, machines[i].state_size))
			return false;
		in += padded(machines[i].state_size);
	}
	started = true;
	return true;
}

void retro_cheat_reset(void) {}
void retro_cheat_set(unsigned, bool, const char *) {}

void *retro_get_memory_data(unsigned id)
{
	return id == RETRO_MEMORY_SAVE_RAM ? nc_link_sram(view) : nullptr;
}

size_t retro_get_memory_size(unsigned id)
{
	return id == RETRO_MEMORY_SAVE_RAM ? nc_link_sram_size(view) : 0;
}

} // extern "C"
