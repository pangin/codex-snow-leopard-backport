/* Directory-relative calls that Rust 1.99's std::fs references directly
 * (directory handles and set_permissions_nofollow). Mac OS X gained the *at
 * family in 10.10, so resolve the directory descriptor to a path first.
 *
 * These live outside getentropy.c because the historical recipes pin that
 * file by digest. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#ifndef AT_FDCWD
#define AT_FDCWD (-2)
#endif
#ifndef AT_SYMLINK_NOFOLLOW
#define AT_SYMLINK_NOFOLLOW 0x0020
#endif
#ifndef AT_REMOVEDIR
#define AT_REMOVEDIR 0x0080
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

int unlinkat(int directory_fd, const char *path, int flags) {
    char resolved[PATH_MAX];
    if ((flags & ~AT_REMOVEDIR) != 0) { errno = EINVAL; return -1; }
    if (resolve_at_path(directory_fd, path, resolved) != 0) return -1;
    return (flags & AT_REMOVEDIR) != 0 ? rmdir(resolved) : unlink(resolved);
}

int renameat(
    int source_fd,
    const char *source,
    int destination_fd,
    const char *destination
) {
    char resolved_source[PATH_MAX];
    char resolved_destination[PATH_MAX];
    if (resolve_at_path(source_fd, source, resolved_source) != 0) return -1;
    if (resolve_at_path(destination_fd, destination, resolved_destination) != 0) return -1;
    return rename(resolved_source, resolved_destination);
}

int fchmodat(int directory_fd, const char *path, mode_t mode, int flags) {
    char resolved[PATH_MAX];
    if ((flags & ~AT_SYMLINK_NOFOLLOW) != 0) { errno = EINVAL; return -1; }
    if (resolve_at_path(directory_fd, path, resolved) != 0) return -1;
    return (flags & AT_SYMLINK_NOFOLLOW) != 0
        ? lchmod(resolved, mode)
        : chmod(resolved, mode);
}
