# Runs ON the Mac (Mac OS X 10.6.8, its own Python 2.6), started by
# collect-snow-leopard-exports.sh. Prints, as JSON, each library named on the
# command line and every library it re-exports: its current version, what it
# re-exports, and the i386 symbols it defines. check-snow-leopard-macho.py
# compares a binary's imports with that list.
import json
import os
import subprocess
import sys


def run(args):
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = process.communicate()
    if process.returncode != 0:
        raise SystemExit("%s failed: %s" % (" ".join(args), err.strip()))
    return out


def load_commands(path):
    """(cmd, fields) for each load command otool prints."""
    commands = []
    current = None
    for line in run(["otool", "-arch", "i386", "-l", path]).splitlines():
        line = line.strip()
        if line.startswith("cmd "):
            current = {"cmd": line.split(None, 1)[1]}
            commands.append(current)
        elif current is not None and " " in line:
            key, value = line.split(None, 1)
            current.setdefault(key, value)
    return commands


def strip_offset(value):
    # "name /usr/lib/libfoo.dylib (offset 24)"
    return value.rsplit(" (offset", 1)[0]


def describe(path):
    commands = load_commands(path)
    version = None
    loads = []
    reexports = []
    umbrella_children = set()
    for command in commands:
        cmd = command["cmd"]
        if cmd == "LC_ID_DYLIB":
            version = command.get("current", "").split()[-1]  # "current version 1.2.3"
        elif cmd == "LC_REEXPORT_DYLIB":
            reexports.append(strip_offset(command["name"]))
        elif cmd in ("LC_LOAD_DYLIB", "LC_LOAD_WEAK_DYLIB"):
            loads.append(strip_offset(command["name"]))
        elif cmd in ("LC_SUB_UMBRELLA", "LC_SUB_LIBRARY"):
            umbrella_children.add(strip_offset(command.get("sub_umbrella", command.get("sub_library", ""))))
    # Older umbrellas name the sub-frameworks they re-export instead.
    for load in loads:
        base = os.path.basename(load)
        stem = base.split(".")[0]
        if base in umbrella_children or stem in umbrella_children:
            reexports.append(load)
    # The 10.6 nm has no -U: defined lines are "VALUE TYPE NAME", undefined
    # ones "U NAME", indirect ones "I NAME (indirect for OTHER)".
    symbols = []
    for line in run(["nm", "-arch", "i386", "-g", path]).splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] not in ("U", "u"):
            symbols.append(fields[2])
        elif len(fields) >= 2 and fields[0] == "I":
            symbols.append(fields[1])
    return {
        "current_version": version,
        "reexports": sorted(set(reexports)),
        "symbols": sorted(set(symbols)),
    }


def main():
    libraries = {}
    queue = list(sys.argv[1:])
    while queue:
        path = queue.pop(0)
        if path in libraries:
            continue
        if not os.path.exists(path):
            libraries[path] = None
            continue
        libraries[path] = describe(path)
        queue.extend(libraries[path]["reexports"])
    missing = sorted(path for path, value in libraries.items() if value is None)
    if missing:
        raise SystemExit("not on this Mac: %s" % ", ".join(missing))
    version = run(["sw_vers", "-productVersion"]).strip()
    build = run(["sw_vers", "-buildVersion"]).strip()
    json.dump(
        {
            "schema_version": 1,
            "source": {"os_version": version, "os_build": build, "architecture": "i386"},
            "libraries": libraries,
        },
        sys.stdout,
        sort_keys=True,
        separators=(",", ":"),
    )


main()
