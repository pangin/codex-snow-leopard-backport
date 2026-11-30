#include <CoreFoundation/CoreFoundation.h>
#include <errno.h>
#include <fcntl.h>
#include <mach/mach_time.h>
#include <limits.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include "codex_sl_compat.h"

#ifndef CLOCK_REALTIME
#define CLOCK_REALTIME 0
#endif
#ifndef CLOCK_MONOTONIC
#define CLOCK_MONOTONIC 6
#endif
#ifndef AT_FDCWD
#define AT_FDCWD (-2)
#endif
#ifndef O_CLOEXEC
#define O_CLOEXEC 0x01000000
#endif
#ifndef AT_SYMLINK_NOFOLLOW
#define AT_SYMLINK_NOFOLLOW 0x0020
#endif

static int resolve_at_path(int directory_fd, const char *path, char resolved[PATH_MAX]) {
    if (path == NULL) { errno = EFAULT; return -1; }
    if (path[0] == '/' || directory_fd == AT_FDCWD) {
        if (strlcpy(resolved, path, PATH_MAX) >= PATH_MAX) {
            errno = ENAMETOOLONG;
            return -1;
        }
        return 0;
    }

    char directory[PATH_MAX];
    if (fcntl(directory_fd, F_GETPATH, directory) == -1) return -1;
    int length = snprintf(resolved, PATH_MAX, "%s/%s", directory, path);
    if (length < 0 || length >= PATH_MAX) {
        errno = ENAMETOOLONG;
        return -1;
    }
    return 0;
}

static int fill_random(void *buffer, size_t length) {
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

int getentropy(void *buffer, size_t length) {
    if (length > 256) { errno = EIO; return -1; }
    return fill_random(buffer, length);
}

/* CommonCrypto added this public entry point after Snow Leopard. Rust 1.95
 * uses it as the Apple random source, so provide the same zero-on-success
 * contract from /dev/urandom. */
int CCRandomGenerateBytes(void *buffer, size_t length) {
    return fill_random(buffer, length) == 0 ? 0 : -1;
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

int clock_getres(clock_id_t clock_id, struct timespec *tp) {
    if (tp == NULL) { errno = EINVAL; return -1; }
    tp->tv_sec = 0;
    if (clock_id == CLOCK_REALTIME) {
        tp->tv_nsec = 1000L;
        return 0;
    }
    if (clock_id == CLOCK_MONOTONIC || clock_id == 4 || clock_id == 8 || clock_id == 9) {
        mach_timebase_info_data_t tb;
        if (mach_timebase_info(&tb) != KERN_SUCCESS || tb.denom == 0) {
            errno = EINVAL;
            return -1;
        }
        tp->tv_nsec = (long)(((uint64_t)tb.numer + tb.denom - 1) / tb.denom);
        if (tp->tv_nsec < 1) tp->tv_nsec = 1;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

size_t strnlen(const char *value, size_t maximum) {
    const void *end = memchr(value, '\0', maximum);
    return end == NULL ? maximum : (size_t)((const char *)end - value);
}

/* clonefile/APFS is newer than Snow Leopard. Returning ENOTSUP makes modern
 * callers take their ordinary byte-copy fallback. */
int fclonefileat(int source_fd, int destination_dir_fd, const char *destination, uint32_t flags) {
    (void)source_fd;
    (void)destination_dir_fd;
    (void)destination;
    (void)flags;
    errno = ENOTSUP;
    return -1;
}

int openat(int directory_fd, const char *path, int flags, ...) {
    char resolved[PATH_MAX];
    if (resolve_at_path(directory_fd, path, resolved) != 0) return -1;

    mode_t mode = 0;
    if ((flags & O_CREAT) != 0) {
        va_list arguments;
        va_start(arguments, flags);
        mode = (mode_t)va_arg(arguments, int);
        va_end(arguments);
    }

    int fd = (flags & O_CREAT) != 0
        ? open(resolved, flags & ~O_CLOEXEC, mode)
        : open(resolved, flags & ~O_CLOEXEC);
    if (fd == -1 || (flags & O_CLOEXEC) == 0) return fd;
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) == -1) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    return fd;
}

int mkdirat(int directory_fd, const char *path, mode_t mode) {
    char resolved[PATH_MAX];
    if (resolve_at_path(directory_fd, path, resolved) != 0) return -1;
    return mkdir(resolved, mode);
}

static int fstatat_impl(
    int directory_fd,
    const char *path,
    struct stat *status,
    int flags
) {
    char resolved[PATH_MAX];
    if (status == NULL) { errno = EFAULT; return -1; }
    if ((flags & ~AT_SYMLINK_NOFOLLOW) != 0) { errno = EINVAL; return -1; }
    if (resolve_at_path(directory_fd, path, resolved) != 0) return -1;
    return (flags & AT_SYMLINK_NOFOLLOW) != 0
        ? lstat(resolved, status)
        : stat(resolved, status);
}

int fstatat(int directory_fd, const char *path, struct stat *status, int flags) {
    return fstatat_impl(directory_fd, path, status, flags);
}

/* On 32-bit Darwin, Rust's libc bindings request the 64-bit-inode symbol
 * spelling directly. The assembly name prevents Clang from adding a second
 * Mach-O underscore. */
int codex_fstatat_inode64(
    int directory_fd,
    const char *path,
    struct stat *status,
    int flags
) __asm("_fstatat$INODE64");

int codex_fstatat_inode64(
    int directory_fd,
    const char *path,
    struct stat *status,
    int flags
) {
    return fstatat_impl(directory_fd, path, status, flags);
}

static int list_processes(
    int selector,
    int query_value,
    int match_value,
    int (*matches)(const struct kinfo_proc *, int),
    void *buffer,
    int buffer_size
) {
    int mib[4] = { CTL_KERN, KERN_PROC, selector, query_value };
    size_t bytes = 0;
    if (sysctl(mib, 4, NULL, &bytes, NULL, 0) != 0) return -1;
    if (bytes == 0) return 0;

    struct kinfo_proc *entries = (struct kinfo_proc *)malloc(bytes);
    if (entries == NULL) { errno = ENOMEM; return -1; }
    if (sysctl(mib, 4, entries, &bytes, NULL, 0) != 0) {
        int saved = errno;
        free(entries);
        errno = saved;
        return -1;
    }

    int capacity = buffer_size > 0
        ? buffer_size / (int)sizeof(pid_t)
        : 0;
    pid_t *output = (pid_t *)buffer;
    int count = 0;
    size_t entry_count = bytes / sizeof(struct kinfo_proc);
    size_t index;
    for (index = 0; index < entry_count; ++index) {
        if (!matches(&entries[index], match_value)) continue;
        if (output != NULL && count < capacity) {
            output[count] = entries[index].kp_proc.p_pid;
        }
        ++count;
    }
    free(entries);
    if (buffer == NULL || buffer_size == 0) return count;
    return count < capacity ? count : capacity;
}

static int matches_parent(const struct kinfo_proc *entry, int parent) {
    return entry->kp_eproc.e_ppid == parent;
}

static int matches_process_group(const struct kinfo_proc *entry, int process_group) {
    return entry->kp_eproc.e_pgid == process_group;
}

int proc_listchildpids(int parent, void *buffer, int buffer_size) {
    return list_processes(KERN_PROC_ALL, 0, parent, matches_parent, buffer, buffer_size);
}

int proc_listpgrppids(int process_group, void *buffer, int buffer_size) {
    return list_processes(
        KERN_PROC_PGRP,
        process_group,
        process_group,
        matches_process_group,
        buffer,
        buffer_size
    );
}

/* Diagnostics treats any failure as an unavailable sample. Snow Leopard has
 * getrusage, but not the later rusage_info_v0 ABI expected by libc. */
int proc_pid_rusage(int pid, int flavor, void *buffer) {
    (void)pid;
    (void)flavor;
    (void)buffer;
    errno = ENOSYS;
    return -1;
}

/* ARC's optimized entry points were added after 10.6. These implementations
 * preserve the ownership contract using the Objective-C 1/2 runtime messages
 * that Snow Leopard already provides. */
void *objc_retain(void *object) {
    if (object == NULL) return NULL;
    return (void *)objc_msgSend((id)object, sel_registerName("retain"));
}

void objc_release(void *object) {
    if (object == NULL) return;
    (void)objc_msgSend((id)object, sel_registerName("release"));
}

void *objc_retainAutoreleasedReturnValue(void *object) {
    return objc_retain(object);
}

void *objc_autoreleasePoolPush(void) {
    Class pool_class = (Class)objc_getClass("NSAutoreleasePool");
    if (pool_class == Nil) return NULL;
    id pool = objc_msgSend((id)pool_class, sel_registerName("alloc"));
    return (void *)objc_msgSend(pool, sel_registerName("init"));
}

void objc_autoreleasePoolPop(void *pool) {
    if (pool == NULL) return;
    (void)objc_msgSend((id)pool, sel_registerName("drain"));
}

/* PKCS#12/key import is optional for the CLI's client-only HTTPS path. The
 * API did not exist on 10.6, so report the documented unimplemented status if
 * a caller explicitly requests it. */
int32_t SecItemImport(
    const void *imported_data,
    const void *file_name_or_extension,
    uint32_t *input_format,
    uint32_t *item_type,
    uint32_t flags,
    const void *key_parameters,
    void *keychain,
    const void **out_items
) {
    (void)imported_data;
    (void)file_name_or_extension;
    (void)input_format;
    (void)item_type;
    (void)flags;
    (void)key_parameters;
    (void)keychain;
    if (out_items != NULL) *out_items = NULL;
    errno = ENOSYS;
    return -4; /* errSecUnimplemented */
}
