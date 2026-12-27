/* Two machines must read the same clock, so a core sees a fixed date. */
#include <sys/time.h>
#include <time.h>

#include "netcore.h"

/* 2000-01-01T00:00:00Z */
time_t nc_clock = 946684800;

time_t __wrap_time(time_t *out)
{
	if (out)
		*out = nc_clock;
	return nc_clock;
}

int __wrap_gettimeofday(struct timeval *tv, void *tz)
{
	(void)tz;
	tv->tv_sec = nc_clock;
	tv->tv_usec = 0;
	return 0;
}

int __wrap_clock_gettime(clockid_t clock, struct timespec *ts)
{
	(void)clock;
	ts->tv_sec = nc_clock;
	ts->tv_nsec = 0;
	return 0;
}

/* The players may live in different time zones, so local time is UTC. */
struct tm *__wrap_localtime(const time_t *when) { return gmtime(when); }

struct tm *__wrap_localtime_r(const time_t *when, struct tm *out)
{
	return gmtime_r(when, out);
}

time_t __wrap_mktime(struct tm *when) { return timegm(when); }
