/* Flat C interface every netplay core exports to JavaScript. */
#ifndef ROMM_NETCORE_H
#define ROMM_NETCORE_H

#include <stdint.h>

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define NC_EXPORT EMSCRIPTEN_KEEPALIVE
#else
#define NC_EXPORT
#endif

#define NC_MAX_PORTS 4
#define NC_MAX_SLOTS 64

/* Bumped whenever a build could emulate the same inputs differently. */
#define NC_PROTOCOL 1

#endif
