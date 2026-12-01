#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/acl.h>
#include <time.h>
#include <unistd.h>

#ifndef AT_FDCWD
#define AT_FDCWD (-2)
#endif

extern int getentropy(void *buffer, size_t length);
extern int clock_gettime(int clock_id, struct timespec *value);
extern int openat(int directory_fd, const char *path, int flags, ...);
extern int mkdirat(int directory_fd, const char *path, mode_t mode);
extern int fstatat(int directory_fd, const char *path, struct stat *status, int flags);
extern int unlinkat(int directory_fd, const char *path, int flags);
extern int renameat(int source_fd, const char *source, int destination_fd, const char *destination);
extern int fchmodat(int directory_fd, const char *path, mode_t mode, int flags);
extern int acl_get_permset_mask_np(acl_entry_t entry, uint64_t *mask_out);
extern int proc_listchildpids(int parent, void *buffer, int buffer_size);
extern int proc_listpgrppids(int process_group, void *buffer, int buffer_size);
extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *pool);
extern int32_t SecItemImport(
    const void *,
    const void *,
    uint32_t *,
    uint32_t *,
    uint32_t,
    const void *,
    void *,
    const void **
);

extern int32_t SecTrustSetOCSPResponse(void *trust, const void *response_data);

static void fail(const char *message) {
    fprintf(stderr, "FAIL: %s: %s\n", message, strerror(errno));
    exit(1);
}

int main(void) {
    unsigned char random_bytes[32] = {0};
    if (getentropy(random_bytes, sizeof(random_bytes)) != 0) fail("getentropy");
    int all_zero = 1;
    size_t index;
    for (index = 0; index < sizeof(random_bytes); ++index) {
        if (random_bytes[index] != 0) all_zero = 0;
    }
    if (all_zero) {
        errno = EIO;
        fail("getentropy returned only zero bytes");
    }

    struct timespec first;
    struct timespec second;
    if (clock_gettime(8, &first) != 0) fail("clock_gettime first");
    usleep(10000);
    if (clock_gettime(8, &second) != 0) fail("clock_gettime second");
    if (second.tv_sec < first.tv_sec ||
        (second.tv_sec == first.tv_sec && second.tv_nsec <= first.tv_nsec)) {
        errno = EIO;
        fail("monotonic clock did not advance");
    }

    char temporary[] = "/tmp/codex-sl-compat.XXXXXX";
    if (mkdtemp(temporary) == NULL) fail("mkdtemp");
    int directory = open(temporary, O_RDONLY);
    if (directory < 0) fail("open temporary directory");
    if (mkdirat(directory, "child", 0700) != 0) fail("mkdirat");

    int file = openat(directory, "child/probe", O_CREAT | O_RDWR, 0600);
    if (file < 0) fail("openat");
    if (write(file, "snow-leopard", 12) != 12) fail("write");
    close(file);

    struct stat status;
    if (fstatat(directory, "child/probe", &status, 0) != 0) fail("fstatat");
    if (status.st_size != 12) {
        errno = EIO;
        fail("fstatat returned the wrong size");
    }

    if (fchmodat(directory, "child/probe", 0640, 0) != 0) fail("fchmodat");
    if (fstatat(directory, "child/probe", &status, 0) != 0) fail("fstatat after fchmodat");
    if ((status.st_mode & 0777) != 0640) {
        errno = EIO;
        fail("fchmodat did not set the mode");
    }
    if (renameat(directory, "child/probe", directory, "child/renamed") != 0) fail("renameat");
    if (fstatat(directory, "child/probe", &status, 0) == 0) {
        errno = EEXIST;
        fail("renameat left the source in place");
    }
    if (unlinkat(directory, "child/renamed", 0) != 0) fail("unlinkat file");
    /* 0x0080 is AT_REMOVEDIR. */
    if (unlinkat(directory, "child", 0x0080) != 0) fail("unlinkat directory");
    if (fstatat(directory, "child", &status, 0) == 0) {
        errno = EEXIST;
        fail("unlinkat left the directory in place");
    }

    /* An in-memory ACL entry with two permissions: the mask must name
     * exactly those, with the kernel's bit values. */
    acl_t acl = acl_init(1);
    acl_entry_t acl_entry;
    acl_permset_t acl_permissions;
    uint64_t acl_mask = 0;
    if (acl == NULL) fail("acl_init");
    if (acl_create_entry(&acl, &acl_entry) != 0) fail("acl_create_entry");
    if (acl_get_permset(acl_entry, &acl_permissions) != 0) fail("acl_get_permset");
    if (acl_get_permset_mask_np(acl_entry, &acl_mask) != 0) fail("empty ACL mask");
    if (acl_mask != 0) {
        errno = EINVAL;
        fail("empty ACL entry has permissions");
    }
    if (acl_add_perm(acl_permissions, ACL_DELETE) != 0 ||
        acl_add_perm(acl_permissions, ACL_READ_DATA) != 0 ||
        acl_set_permset(acl_entry, acl_permissions) != 0) {
        fail("building the ACL entry");
    }
    if (acl_get_permset_mask_np(acl_entry, &acl_mask) != 0) fail("acl_get_permset_mask_np");
    if (acl_mask != (((uint64_t)1 << 4) | ((uint64_t)1 << 1))) {
        errno = EINVAL;
        fail("ACL mask does not match the entry");
    }
    if (acl_get_permset_mask_np(NULL, &acl_mask) != -1 || errno != EINVAL) {
        errno = EINVAL;
        fail("ACL mask accepted a null entry");
    }
    acl_free(acl);

    int process_capacity = proc_listpgrppids(getpgrp(), NULL, 0);
    if (process_capacity <= 0) fail("proc_listpgrppids sizing");
    process_capacity += 8;
    pid_t *process_ids = (pid_t *)calloc(
        (size_t)process_capacity,
        sizeof(pid_t)
    );
    if (process_ids == NULL) fail("proc_listpgrppids allocation");
    int process_count = proc_listpgrppids(
        getpgrp(),
        process_ids,
        process_capacity * (int)sizeof(pid_t)
    );
    if (process_count <= 0) fail("proc_listpgrppids");
    int found_self = 0;
    int process_index;
    for (process_index = 0; process_index < process_count; ++process_index) {
        if (process_ids[process_index] == getpid()) found_self = 1;
    }
    if (!found_self) {
        errno = ESRCH;
        fail("proc_listpgrppids omitted the current process");
    }
    free(process_ids);

    int child_capacity = proc_listchildpids(getppid(), NULL, 0);
    if (child_capacity <= 0) fail("proc_listchildpids sizing");
    child_capacity += 8;
    pid_t *child_ids = (pid_t *)calloc((size_t)child_capacity, sizeof(pid_t));
    if (child_ids == NULL) fail("proc_listchildpids allocation");
    int child_count = proc_listchildpids(
        getppid(),
        child_ids,
        child_capacity * (int)sizeof(pid_t)
    );
    if (child_count <= 0) fail("proc_listchildpids");
    found_self = 0;
    for (process_index = 0; process_index < child_count; ++process_index) {
        if (child_ids[process_index] == getpid()) found_self = 1;
    }
    if (!found_self) {
        errno = ESRCH;
        fail("proc_listchildpids omitted the current process");
    }
    free(child_ids);

    void *pool = objc_autoreleasePoolPush();
    if (pool == NULL) {
        errno = EIO;
        fail("objc_autoreleasePoolPush");
    }
    objc_autoreleasePoolPop(pool);

    if (SecItemImport(NULL, NULL, NULL, NULL, 0, NULL, NULL, NULL) != -4) {
        errno = EIO;
        fail("SecItemImport compatibility result");
    }

    /* The older track's stand-in accepts a stapled response and uses none. */
    if (SecTrustSetOCSPResponse(NULL, NULL) != 0) {
        errno = EIO;
        fail("SecTrustSetOCSPResponse compatibility result");
    }

    close(directory);
    rmdir(temporary);

    puts("compat-runtime-probe: PASS");
    return 0;
}
