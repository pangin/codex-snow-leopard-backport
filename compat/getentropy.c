#include <errno.h>
#include <fcntl.h>
#include <mach/mach_time.h>
#include <stddef.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef CLOCK_REALTIME
#define CLOCK_REALTIME 0
#endif
#ifndef CLOCK_MONOTONIC
#define CLOCK_MONOTONIC 6
#endif

int getentropy(void *buffer, size_t length) {
    if (length > 256) { errno = EIO; return -1; }
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd < 0) return -1;
    unsigned char *p = (unsigned char *)buffer;
    size_t done = 0;
    while (done < length) {
        ssize_t n = read(fd, p + done, length - done);
        if (n <= 0) { int saved = errno; close(fd); errno = saved; return -1; }
        done += (size_t)n;
    }
    close(fd);
    return 0;
}

int clock_gettime(clock_id_t clock_id, struct timespec *tp) {
    if (tp == NULL) { errno = EINVAL; return -1; }
    if (clock_id == CLOCK_REALTIME) {
        struct timeval tv;
        if (gettimeofday(&tv, NULL) != 0) return -1;
        tp->tv_sec = tv.tv_sec;
        tp->tv_nsec = (long)tv.tv_usec * 1000L;
        return 0;
    }
    /* Darwin 10.6 exposes CLOCK_UPTIME_RAW (8) to Rust's Instant API.
     * Use the same monotonic Mach clock for both the modern and legacy IDs. */
    if (clock_id == CLOCK_MONOTONIC || clock_id == 4 || clock_id == 8 || clock_id == 9) {
        static mach_timebase_info_data_t tb;
        if (tb.denom == 0 && mach_timebase_info(&tb) != KERN_SUCCESS) { errno = EINVAL; return -1; }
        uint64_t ticks = mach_absolute_time();
        uint64_t nanos = ticks * (uint64_t)tb.numer / (uint64_t)tb.denom;
        tp->tv_sec = (time_t)(nanos / 1000000000ULL);
        tp->tv_nsec = (long)(nanos % 1000000000ULL);
        return 0;
    }
    errno = EINVAL;
    return -1;
}
