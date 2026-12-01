/*
 * SecTrustSetOCSPResponse for Mac OS X 10.6.
 *
 * The function hands a stapled OCSP response to a trust object before it is
 * evaluated. It arrived in OS X 10.9; the 10.6 Security framework has no way
 * to take such a response. rustls-platform-verifier calls it, through
 * security-framework, whenever a server staples one, and treats a failure as
 * an invalid certificate, so reporting "unimplemented" would refuse every
 * server that staples.
 *
 * This accepts the call and passes nothing on. The evaluation that follows
 * is the system's own and is not changed: the chain, the host name and the
 * validity dates are checked as before, and revocation is checked the way
 * 10.6 checks it without a staple. What is lost is exactly what 10.6 cannot
 * do: use the stapled response.
 */

#include <stdint.h>

int32_t SecTrustSetOCSPResponse(void *trust, const void *response_data) {
    (void)trust;
    (void)response_data;
    return 0; /* errSecSuccess */
}
