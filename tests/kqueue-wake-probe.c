/*
 * Which ways of waking a kqueue poller lose wakes on this system?
 *
 * The property an I/O driver's waker needs: once wake() has been entered,
 * the thread that polls the kqueue returns from kevent() at least once
 * more. Producers publish a sequence number and call wake(); the poller
 * copies the published number every time kevent() returns. A producer whose
 * number is not acknowledged within two seconds has lost a wake.
 *
 * Forms:
 *   published  mio 1.2.4 on Darwin: no setup; every wake is one change,
 *              EV_ADD | EV_ONESHOT with NOTE_TRIGGER
 *   twice      the same change twice in one kevent() call (what
 *              patches/mio-waker/mio-wake-twice-snow-leopard.patch does)
 *   setup      mio up to 1.2.0: EV_ADD | EV_CLEAR | EV_RECEIPT once, then
 *              EV_ADD | EV_RECEIPT with NOTE_TRIGGER for every wake
 *
 * Mac OS X 10.6.8 (i386), 2026-12-01: "published" loses every other wake,
 * because 10.6 does not trigger an EVFILT_USER event in the change that
 * adds it; "twice" and "setup" lose none in 50,000 wakes from one, two or
 * four producers.
 *
 * Build on the Mac:  gcc -arch i386 -O1 -Wall -o kqueue-wake-probe kqueue-wake-probe.c
 * Run:               ./kqueue-wake-probe            (all forms; exit 0 when
 *                                                    twice and setup lose nothing)
 *                    ./kqueue-wake-probe FORM PRODUCERS WAKES
 */
#include <sys/types.h>
#include <sys/event.h>
#include <sys/time.h>
#include <errno.h>
#include <fcntl.h>
#include <libkern/OSAtomic.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum form { PUBLISHED, TWICE, SETUP };

static int kq = -1, waker = -1;
static enum form form = TWICE;
static int wakes = 1000;
static volatile int32_t published = 0;
static volatile int32_t acknowledged = 0;
static volatile int32_t lost = 0;

static int wake(void) {
    struct kevent change[2], receipt;
    if (form == SETUP) {
        EV_SET(&change[0], 0, EVFILT_USER, EV_ADD | EV_RECEIPT, NOTE_TRIGGER, 0, NULL);
        return kevent(waker, change, 1, &receipt, 1, NULL) < 0 ? -1 : 0;
    }
    EV_SET(&change[0], 0, EVFILT_USER, EV_ADD | EV_ONESHOT, NOTE_TRIGGER, 0, NULL);
    change[1] = change[0];
    return kevent(waker, change, form == TWICE ? 2 : 1, NULL, 0, NULL);
}

static void *poller(void *unused) {
    (void)unused;
    for (;;) {
        struct kevent events[16];
        int32_t seen = published;
        int count = kevent(kq, NULL, 0, events, 16, NULL);
        if (count < 0) {
            if (errno == EINTR) continue;
            perror("poller kevent");
            exit(2);
        }
        /* Everything published before this return has now been seen. */
        seen = published;
        acknowledged = seen;
    }
    return NULL;
}

static void *producer(void *unused) {
    int round;
    (void)unused;
    for (round = 0; round < wakes; ++round) {
        int32_t mine = OSAtomicIncrement32((int32_t *)&published);
        int waited = 0;
        if (wake() != 0) {
            perror("wake");
            exit(2);
        }
        while (acknowledged < mine) {
            if (++waited > 20000) { /* two seconds */
                OSAtomicIncrement32((int32_t *)&lost);
                wake(); /* let the run go on and count */
                break;
            }
            usleep(100);
        }
    }
    return NULL;
}

static int run(enum form which, int producers, int count) {
    static const char *const names[] = {"published", "twice", "setup"};
    pthread_t poll_thread, threads[8];
    struct kevent change, receipt;
    int index;

    form = which;
    wakes = count;
    published = acknowledged = lost = 0;
    kq = kqueue();
    waker = kq < 0 ? -1 : fcntl(kq, F_DUPFD, 0);
    if (kq < 0 || waker < 0) {
        perror("kqueue");
        exit(2);
    }
    if (form == SETUP) {
        EV_SET(&change, 0, EVFILT_USER, EV_ADD | EV_CLEAR | EV_RECEIPT, 0, 0, NULL);
        if (kevent(waker, &change, 1, &receipt, 1, NULL) < 0) {
            perror("setup");
            exit(2);
        }
    }
    /* The poller of an earlier run stays blocked on its own, abandoned queue. */
    pthread_create(&poll_thread, NULL, poller, NULL);
    pthread_detach(poll_thread);
    usleep(200000);
    for (index = 0; index < producers; ++index) pthread_create(&threads[index], NULL, producer, NULL);
    for (index = 0; index < producers; ++index) pthread_join(threads[index], NULL);
    printf("%-9s %d producer(s) x %d wakes: %d lost\n", names[which], producers, count, (int)lost);
    fflush(stdout);
    return (int)lost;
}

int main(int argc, char **argv) {
    int failures = 0, producers;

    if (argc == 4) {
        enum form which = strcmp(argv[1], "published") == 0 ? PUBLISHED
                        : strcmp(argv[1], "setup") == 0 ? SETUP : TWICE;
        producers = atoi(argv[2]);
        if (producers < 1 || producers > 8) return 2;
        return run(which, producers, atoi(argv[3])) == 0 ? 0 : 1;
    }
    /* Informative: fails on 10.6, passes where the adding change triggers. */
    run(PUBLISHED, 1, 4);
    for (producers = 1; producers <= 4; producers *= 2) {
        failures += run(TWICE, producers, 50000) != 0;
        failures += run(SETUP, producers, 50000) != 0;
    }
    puts(failures == 0 ? "kqueue-wake-probe: PASS" : "kqueue-wake-probe: FAIL");
    return failures == 0 ? 0 : 1;
}
