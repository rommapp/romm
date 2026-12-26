/* Two machines must read the same clock, so a core sees a fixed date. */
#include <sys/time.h>
#include <time.h>

/* 2000-01-01T00:00:00Z */
#define FIXED_EPOCH 946684800

time_t __wrap_time(time_t *out)
{
	if (out)
		*out = FIXED_EPOCH;
	return FIXED_EPOCH;
}

int __wrap_gettimeofday(struct timeval *tv, void *tz)
{
	(void)tz;
	tv->tv_sec = FIXED_EPOCH;
	tv->tv_usec = 0;
	return 0;
}

int __wrap_clock_gettime(clockid_t clock, struct timespec *ts)
{
	(void)clock;
	ts->tv_sec = FIXED_EPOCH;
	ts->tv_nsec = 0;
	return 0;
}
