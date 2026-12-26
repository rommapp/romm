/* Flat C interface every netplay core exports to JavaScript. */
#ifndef ROMM_NETCORE_H
#define ROMM_NETCORE_H

#include <stdint.h>
#include <time.h>

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define NC_EXPORT EMSCRIPTEN_KEEPALIVE
#else
#define NC_EXPORT
#endif

#define NC_MAX_PORTS 4
#define NC_MAX_SLOTS 64

/* The buttons a core may see. gambatte hides turbo on X and Y, whose counters
 * its state leaves out, so its build masks them. */
#ifndef NC_PAD_MASK
#define NC_PAD_MASK 0xffff
#endif

/* Bumped whenever a build could emulate the same inputs differently. */
#define NC_PROTOCOL 1

#ifdef __cplusplus
extern "C" {
#endif

/* The date a core reads; one with a running clock moves it from its state. */
extern time_t nc_clock;

/* Whether the frame being run is neither shown nor heard. */
int nc_muted(void);

#ifdef __cplusplus
}
#endif

#endif
