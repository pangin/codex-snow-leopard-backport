#!/bin/sh
# Which Seatbelt profile forms does this system's sandbox-exec accept?
#
# Codex runs the commands of a session under sandbox-exec with a profile
# written for current macOS. Mac OS X 10.6 refuses that profile at its first
# newer form ("unbound variable: same-sandbox"), so `codex sandbox CMD`, and
# every command a session runs in a sandboxed mode, fails there before the
# command starts. This lists, form by form, what a profile for 10.6 could
# and could not use: each form is added to an otherwise permissive profile
# and /usr/bin/true is run. It then checks that a closed profile built only
# from accepted forms is enforced.
#
# Mac OS X 10.6.8, 2026-12-01: refused are same-sandbox, process-info*,
# process-exec*, path, vnode-type, the sysctl-name filters, iokit-open, the
# ipc-posix-name filters and ipc-posix-shm-read-data, pseudo-tty, extension,
# require-not, socket-domain, user-preference-read and file-map-executable.
# Accepted are the signal targets self, pgrp and others, literal, regex and
# subpath, require-all and require-any, unfiltered sysctl-read, mach-lookup
# by name, ipc-posix-sem and ipc-posix-shm, file-ioctl, system-socket, the
# network filters, and parameters set with -D. With a closed default a write
# inside the allowed folder succeeds and one outside it is denied.
#
# Run on the Mac:  sh seatbelt-forms-probe.sh
set -u
try() {
    label=$1
    profile=$2
    if out=$(sandbox-exec -p "(version 1)(allow default)$profile" /usr/bin/true 2>&1); then
        echo "ok      $label"
    else
        echo "REFUSED $label -- $(echo "$out" | head -n 1 | cut -c1-90)"
    fi
}
try 'signal target same-sandbox'      '(allow signal (target same-sandbox))'
try 'signal target self'              '(allow signal (target self))'
try 'signal target pgrp'              '(allow signal (target pgrp))'
try 'signal target others'            '(allow signal (target others))'
try 'process-info*'                   '(allow process-info*)'
try 'vnode-type'                      '(allow file-write-data (require-all (path "/dev/null") (vnode-type CHARACTER-DEVICE)))'
try 'path filter'                     '(allow file-write-data (path "/dev/null"))'
try 'literal filter'                  '(allow file-write-data (literal "/dev/null"))'
try 'sysctl-name'                     '(allow sysctl-read (sysctl-name "hw.ncpu"))'
try 'sysctl-name-prefix'              '(allow sysctl-read (sysctl-name-prefix "hw."))'
try 'sysctl-name-regex'               '(allow sysctl-read (sysctl-name-regex #"^net.routetable"))'
try 'sysctl-read unfiltered'          '(allow sysctl-read)'
try 'sysctl-write'                    '(deny sysctl-write)'
try 'iokit-registry-entry-class'      '(allow iokit-open (iokit-registry-entry-class "RootDomainUserClient"))'
try 'iokit-user-client-class'         '(allow iokit-open (iokit-user-client-class "RootDomainUserClient"))'
try 'mach-lookup global-name'         '(allow mach-lookup (global-name "com.apple.SecurityServer"))'
try 'mach-lookup local-name'          '(allow mach-lookup (local-name "com.apple.cfprefsd.agent"))'
try 'ipc-posix-sem'                   '(allow ipc-posix-sem)'
try 'ipc-posix-shm'                   '(allow ipc-posix-shm)'
try 'ipc-posix-shm-read-data'         '(allow ipc-posix-shm-read-data)'
try 'ipc-posix-name-regex'            '(allow ipc-posix-shm (ipc-posix-name-regex #"^/x"))'
try 'ipc-posix-name-prefix'           '(allow ipc-posix-shm (ipc-posix-name-prefix "apple."))'
try 'ipc-posix-name'                  '(allow ipc-posix-shm (ipc-posix-name "apple.shm.notification_center"))'
try 'pseudo-tty'                      '(allow pseudo-tty)'
try 'file-ioctl'                      '(allow file-ioctl (literal "/dev/ptmx"))'
try 'extension filter'                '(allow file-read* (require-all (regex #"^/dev/ttys[0-9]+") (extension "com.apple.sandbox.pty")))'
try 'regex filter'                    '(allow file-read* (regex #"^/dev/ttys[0-9]+"))'
try 'subpath filter'                  '(allow file-read* (subpath "/usr"))'
try 'require-all'                     '(allow file-read* (require-all (subpath "/usr") (regex #"lib")))'
try 'require-any'                     '(allow file-read* (require-any (subpath "/usr") (subpath "/bin")))'
try 'require-not'                     '(allow file-read* (require-all (subpath "/usr") (require-not (subpath "/usr/local"))))'
try 'system-socket'                   '(allow system-socket)'
try 'socket-domain'                   '(allow system-socket (require-all (socket-domain AF_SYSTEM) (socket-protocol 2)))'
try 'user-preference-read'            '(allow user-preference-read)'
try 'file-map-executable'             '(allow file-map-executable)'
try 'file-read-metadata'              '(allow file-read-metadata)'
try 'network-outbound'                '(deny network-outbound)'
try 'network remote ip localhost'     '(allow network-outbound (remote ip "localhost:*"))'
try 'network remote unix-socket'      '(allow network-outbound (remote unix-socket (path-literal "/private/var/run/syslog")))'
try 'network-bind local ip'           '(allow network-bind (local ip "localhost:*"))'
try 'process-exec*'                   '(allow process-exec*)'
# A parameter is set with -D; denying the folder a program lives in stops it.
if (sandbox-exec -D ROOT=/usr -p '(version 1)(allow default)(deny file-read* (subpath (param "ROOT")))' /usr/bin/true) >/dev/null 2>&1; then
    echo "note    -D was accepted, but /usr/bin/true ran although /usr was denied"
else
    echo "ok      parameter set with -D"
fi
echo "--- enforcement with a closed default"
work=$(mktemp -d /private/tmp/sbx-probe.XXXXXX)
profile='(version 1)(deny default)(allow process-exec)(allow process-fork)(allow file-read*)(allow sysctl-read)(allow mach-lookup)(allow file-write* (subpath (param "WRITABLE")) (literal "/dev/null"))'
sandbox-exec -D WRITABLE="$work" -p "$profile" /bin/sh -c "echo data > '$work/inside' && echo 'write inside the allowed folder: allowed'; if echo data > /private/tmp/sbx-probe-outside 2>/dev/null; then echo 'write outside: ALLOWED'; else echo 'write outside: denied'; fi; if /usr/bin/nc -z -w 2 192.168.0.1 80 >/dev/null 2>&1; then echo 'network: ALLOWED'; else echo 'network: denied or unreachable'; fi" 2>&1 | head -n 6
rm -rf "$work" /private/tmp/sbx-probe-outside
sw_vers -productVersion
