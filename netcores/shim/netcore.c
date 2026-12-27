/* A libretro frontend with no clock, no devices and no main loop: JavaScript
 * decides when a frame runs and which buttons are held during it. */
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <libretro.h>

#include "netcore.h"

#define WEAK __attribute__((weak))

/* shim/gl.c, for cores that draw with WebGL. */
WEAK bool nc_gl_request(void *callback);
WEAK bool nc_gl_start(void);

/* A core that keeps its own snapshots provides all of these; the others go
 * through retro_serialize. */
WEAK void rollback_core_boot(void);
WEAK void rollback_core_mute(int muted);
WEAK size_t rollback_core_state_size(void);
WEAK int rollback_core_save(unsigned slot);
WEAK int rollback_core_load(unsigned slot);
WEAK uint32_t rollback_core_hash(unsigned slot);
WEAK uint8_t *rollback_core_export(unsigned slot);
WEAK int rollback_core_import(unsigned slot);
WEAK void rollback_core_storage_touched(void);

#define MAX_OPTIONS 128
#define MAX_AUDIO_FRAMES 8192

struct option {
	char *key;
	char *value;
};

static struct option options[MAX_OPTIONS];
static unsigned option_count;
static bool options_dirty;

static uint16_t pads[NC_MAX_PORTS];
/* Left X, left Y, right X, right Y. */
static int16_t sticks[NC_MAX_PORTS][4];

static uint32_t *video;
static size_t video_capacity;
static unsigned video_width, video_height;
static enum retro_pixel_format pixel_format = RETRO_PIXEL_FORMAT_0RGB1555;

static int16_t audio[MAX_AUDIO_FRAMES * 2];
static unsigned audio_frames;

/* A resimulated frame is neither shown nor heard. */
static bool muted;

static uint8_t *slots[NC_MAX_SLOTS];
static size_t slot_size;
static uint8_t *rom;

static void log_line(enum retro_log_level level, const char *fmt, ...)
{
	va_list args;

	if (level < RETRO_LOG_WARN)
		return;
	va_start(args, fmt);
	vfprintf(stderr, fmt, args);
	va_end(args);
}

static const char *find_option(const char *key)
{
	unsigned i;

	for (i = 0; i < option_count; i++)
		if (!strcmp(options[i].key, key))
			return options[i].value;
	return NULL;
}

static bool environment(unsigned cmd, void *data)
{
	switch (cmd) {
	case RETRO_ENVIRONMENT_SET_PIXEL_FORMAT:
		pixel_format = *(const enum retro_pixel_format *)data;
		return true;
	case RETRO_ENVIRONMENT_GET_VARIABLE: {
		struct retro_variable *var = data;
		var->value = var->key ? find_option(var->key) : NULL;
		return var->value != NULL;
	}
	case RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE:
		*(bool *)data = options_dirty;
		options_dirty = false;
		return true;
	case RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY:
	case RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY:
		*(const char **)data = "/";
		return true;
	case RETRO_ENVIRONMENT_GET_LOG_INTERFACE:
		((struct retro_log_callback *)data)->log = log_line;
		return true;
	case RETRO_ENVIRONMENT_GET_INPUT_BITMASKS:
		return true;
	case RETRO_ENVIRONMENT_GET_CAN_DUPE:
		*(bool *)data = true;
		return true;
	case RETRO_ENVIRONMENT_GET_AUDIO_VIDEO_ENABLE:
		/* Bit 0 video, bit 1 audio, bit 2 fast savestates. Muting must not
		 * reach the core: skipping work could change what it computes. */
		*(int *)data = 1 | 2 | 4;
		return true;
	case RETRO_ENVIRONMENT_GET_SAVESTATE_CONTEXT:
		*(int *)data = RETRO_SAVESTATE_CONTEXT_ROLLBACK_NETPLAY;
		return true;
	case RETRO_ENVIRONMENT_SET_HW_RENDER:
		return nc_gl_request && nc_gl_request(data);
	default:
		return false;
	}
}

static void video_refresh(const void *data, unsigned width, unsigned height,
                          size_t pitch)
{
	const uint8_t *row = data;
	uint32_t *out;
	unsigned x, y;

	if (muted || !data)
		return;
	if (data == RETRO_HW_FRAME_BUFFER_VALID) {
		/* Already on the page's canvas; nc_video stays null. */
		video_width = width;
		video_height = height;
		return;
	}
	if ((size_t)width * height > video_capacity) {
		free(video);
		video_capacity = (size_t)width * height;
		video = malloc(video_capacity * sizeof(*video));
	}
	video_width = width;
	video_height = height;
	out = video;
	for (y = 0; y < height; y++, row += pitch) {
		const uint32_t *p32 = (const uint32_t *)row;
		const uint16_t *p16 = (const uint16_t *)row;
		for (x = 0; x < width; x++) {
			uint32_t r, g, b;
			if (pixel_format == RETRO_PIXEL_FORMAT_XRGB8888) {
				r = p32[x] >> 16 & 0xff;
				g = p32[x] >> 8 & 0xff;
				b = p32[x] & 0xff;
			} else if (pixel_format == RETRO_PIXEL_FORMAT_RGB565) {
				r = (p16[x] >> 11 & 31) * 255 / 31;
				g = (p16[x] >> 5 & 63) * 255 / 63;
				b = (p16[x] & 31) * 255 / 31;
			} else {
				r = (p16[x] >> 10 & 31) * 255 / 31;
				g = (p16[x] >> 5 & 31) * 255 / 31;
				b = (p16[x] & 31) * 255 / 31;
			}
			/* Little-endian RGBA, as ImageData wants it. */
			*out++ = 0xff000000u | b << 16 | g << 8 | r;
		}
	}
}

static size_t audio_batch(const int16_t *data, size_t frames)
{
	size_t room = MAX_AUDIO_FRAMES - audio_frames;
	size_t taken = frames < room ? frames : room;

	if (!muted) {
		memcpy(audio + audio_frames * 2, data, taken * 2 * sizeof(*audio));
		audio_frames += taken;
	}
	return frames;
}

static void audio_sample(int16_t left, int16_t right)
{
	int16_t frame[2] = {left, right};

	audio_batch(frame, 1);
}

static void input_poll(void) {}

static int16_t input_state(unsigned port, unsigned device, unsigned index,
                           unsigned id)
{
	if (port >= NC_MAX_PORTS)
		return 0;
	switch (device & RETRO_DEVICE_MASK) {
	case RETRO_DEVICE_JOYPAD:
		if (id == RETRO_DEVICE_ID_JOYPAD_MASK)
			return (int16_t)pads[port];
		return id < 16 ? pads[port] >> id & 1 : 0;
	case RETRO_DEVICE_ANALOG:
		if (index <= RETRO_DEVICE_INDEX_ANALOG_RIGHT && id < 2)
			return sticks[port][index * 2 + id];
		return 0;
	default:
		return 0;
	}
}

int nc_muted(void) { return muted; }

NC_EXPORT int nc_protocol(void) { return NC_PROTOCOL; }

NC_EXPORT void nc_set_option(const char *key, const char *value)
{
	unsigned i;

	options_dirty = true;
	for (i = 0; i < option_count; i++)
		if (!strcmp(options[i].key, key)) {
			free(options[i].value);
			options[i].value = strdup(value);
			return;
		}
	if (option_count == MAX_OPTIONS)
		return;
	options[option_count].key = strdup(key);
	options[option_count++].value = strdup(value);
}

/* Takes ownership of `data`, which must come from malloc. */
NC_EXPORT int nc_load_game(uint8_t *data, size_t size, const char *path)
{
	struct retro_game_info info = {0};
	struct retro_system_info system = {0};
	unsigned i;

	rom = data;
	info.path = path;
	info.data = rom;
	info.size = size;
	retro_set_environment(environment);
	retro_set_video_refresh(video_refresh);
	retro_set_audio_sample(audio_sample);
	retro_set_audio_sample_batch(audio_batch);
	retro_set_input_poll(input_poll);
	retro_set_input_state(input_state);
	retro_init();
	retro_get_system_info(&system);
	if (system.need_fullpath) {
		FILE *file = fopen(path, "wb");
		if (!file || fwrite(rom, 1, size, file) != size)
			return 0;
		fclose(file);
		info.data = NULL;
		info.size = 0;
	}
	if (!retro_load_game(&info))
		return 0;
	for (i = 0; i < NC_MAX_PORTS; i++)
		retro_set_controller_port_device(i, RETRO_DEVICE_JOYPAD);
	if (nc_gl_start && !nc_gl_start())
		return 0;
	if (rollback_core_boot)
		rollback_core_boot();
	slot_size = rollback_core_state_size ? rollback_core_state_size()
	                                     : retro_serialize_size();
	return slot_size > 0;
}

NC_EXPORT double nc_fps(void)
{
	struct retro_system_av_info av = {0};

	retro_get_system_av_info(&av);
	return av.timing.fps;
}

NC_EXPORT double nc_sample_rate(void)
{
	struct retro_system_av_info av = {0};

	retro_get_system_av_info(&av);
	return av.timing.sample_rate;
}

NC_EXPORT double nc_aspect(void)
{
	struct retro_system_av_info av = {0};

	retro_get_system_av_info(&av);
	return av.geometry.aspect_ratio;
}

NC_EXPORT void nc_set_input(unsigned port, uint32_t buttons, uint32_t left,
                            uint32_t right)
{
	if (port >= NC_MAX_PORTS)
		return;
	pads[port] = (uint16_t)(buttons & NC_PAD_MASK);
	sticks[port][0] = (int16_t)(left & 0xffff);
	sticks[port][1] = (int16_t)(left >> 16);
	sticks[port][2] = (int16_t)(right & 0xffff);
	sticks[port][3] = (int16_t)(right >> 16);
}

NC_EXPORT void nc_run(int show)
{
	muted = !show;
	if (rollback_core_mute)
		rollback_core_mute(muted);
	if (show)
		audio_frames = 0;
	retro_run();
}

NC_EXPORT size_t nc_state_size(void) { return slot_size; }

static uint8_t *slot_buffer(unsigned slot)
{
	if (slot >= NC_MAX_SLOTS)
		return NULL;
	if (!slots[slot])
		slots[slot] = calloc(1, slot_size);
	return slots[slot];
}

/* The state as flat bytes. For a core with its own snapshots this is a copy,
 * valid until the next call, and nc_slot_written takes changes back. */
NC_EXPORT uint8_t *nc_slot(unsigned slot)
{
	return rollback_core_export ? rollback_core_export(slot)
	                            : slot_buffer(slot);
}

NC_EXPORT int nc_slot_written(unsigned slot)
{
	return rollback_core_import ? rollback_core_import(slot)
	                            : slot < NC_MAX_SLOTS;
}

NC_EXPORT int nc_save(unsigned slot)
{
	uint8_t *buffer;

	if (rollback_core_save)
		return rollback_core_save(slot);
	buffer = slot_buffer(slot);

	return buffer && retro_serialize(buffer, slot_size);
}

NC_EXPORT int nc_load(unsigned slot)
{
	uint8_t *buffer;

	if (rollback_core_load)
		return rollback_core_load(slot);
	buffer = slot_buffer(slot);

	return buffer && retro_unserialize(buffer, slot_size);
}

/* FNV-1a over 32-bit words: fast enough for an N64 state, and only ever
 * compared between two copies of the same build. */
NC_EXPORT uint32_t nc_hash(unsigned slot)
{
	const uint8_t *buffer;
	uint32_t hash = 2166136261u;
	size_t i;

	if (rollback_core_hash)
		return rollback_core_hash(slot);
	buffer = slot_buffer(slot);

	if (!buffer)
		return 0;
	for (i = 0; i + 4 <= slot_size; i += 4) {
		uint32_t word;
		memcpy(&word, buffer + i, 4);
		hash = (hash ^ word) * 16777619u;
		hash ^= hash >> 15;
	}
	for (; i < slot_size; i++)
		hash = (hash ^ buffer[i]) * 16777619u;
	return hash;
}

/* The caller may write through the pointer until the next frame. */
NC_EXPORT uint8_t *nc_sram(void)
{
	if (rollback_core_storage_touched)
		rollback_core_storage_touched();
	return retro_get_memory_data(RETRO_MEMORY_SAVE_RAM);
}

NC_EXPORT size_t nc_sram_size(void)
{
	return retro_get_memory_size(RETRO_MEMORY_SAVE_RAM);
}

NC_EXPORT uint32_t *nc_video(void) { return video; }
NC_EXPORT unsigned nc_video_width(void) { return video_width; }
NC_EXPORT unsigned nc_video_height(void) { return video_height; }
NC_EXPORT int16_t *nc_audio(void) { return audio; }
NC_EXPORT unsigned nc_audio_frames(void) { return audio_frames; }
