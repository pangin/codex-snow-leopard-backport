/*
 * acl_get_permset_mask_np for Mac OS X 10.6.
 *
 * Mac OS X 10.7 added a call that returns all the permissions of one ACL
 * entry as a bit mask. Codex uses it before it replaces a session file, to
 * refuse an ACL that would deny deleting the replacement. 10.6 can answer
 * the same question one permission at a time, so the mask is assembled from
 * acl_get_perm_np. The bit values are the kernel's and have not changed.
 */
#include <errno.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/acl.h>

int acl_get_permset_mask_np(acl_entry_t entry, uint64_t *mask_out)
{
    /* Bits 1 to 13 are ACL_READ_DATA to ACL_CHANGE_OWNER; bit 20 is
     * ACL_SYNCHRONIZE, which later systems define. */
    static const unsigned char bits[] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 20};
    acl_permset_t permissions;
    uint64_t mask = 0;
    size_t index;

    if (entry == NULL || mask_out == NULL) {
        errno = EINVAL;
        return -1;
    }
    if (acl_get_permset(entry, &permissions) != 0) {
        return -1;
    }
    for (index = 0; index < sizeof(bits) / sizeof(bits[0]); index++) {
        uint64_t bit = (uint64_t)1 << bits[index];
        int saved_errno = errno;
        int held = acl_get_perm_np(permissions, (acl_perm_t)bit);

        if (held > 0) {
            mask |= bit;
        } else if (held < 0) {
            /* A permission this system does not know cannot be set. */
            if (errno != EINVAL) {
                return -1;
            }
            errno = saved_errno;
        }
    }
    *mask_out = mask;
    return 0;
}
