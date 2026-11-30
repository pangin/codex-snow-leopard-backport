#ifndef CODEX_SL_COMPAT_H
#define CODEX_SL_COMPAT_H

#ifndef __ASSEMBLER__

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Added to macOS after Snow Leopard; implemented by libcodex_sl_compat.a. */
int getentropy(void *buffer, size_t length);

#ifdef __cplusplus
}
#endif

#endif /* !__ASSEMBLER__ */

#endif
