#!/usr/bin/env python3
"""Run a build and keep its compilers inside the memory limit by pausing some.

Cargo starts as many compilers as it has jobs, whatever they need. Near the
end of a Codex build several of the largest crates compile at once and
together outgrow the builder; the kernel then kills one of them and its work,
often twenty minutes of it, is lost.

This runs the given command and watches the compilers below it:

- While one compiler is large, every other one is paused (SIGSTOP), the
  moment it is seen. The largest crate needs most of the builder by itself,
  so the others must be stopped while they are still small: a paused
  compiler keeps the memory it has.
- When the compilers together pass the high mark, the youngest is paused.
- When no large compiler is running and memory is below the low mark, or
  nothing is running at all, the oldest paused compiler continues.

At least one compiler always runs. Nothing is killed and no output changes:
a paused compiler resumes exactly where it stopped.

    memory-governor.py [options] -- command [argument ...]

The limit is the container's memory limit when it has one, otherwise the
machine's memory. The exit status is the command's.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def memory_limit() -> int:
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(path).read_text(encoding="ascii").strip()
        except OSError:
            continue
        # An unlimited group reports "max" or a number far beyond any machine.
        if raw.isdigit() and int(raw) < 1 << 50:
            return int(raw)
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("cannot determine the memory limit")


class Process:
    __slots__ = ("pid", "parent", "name", "state", "started", "resident")

    def __init__(self, pid: int):
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        # The name is in parentheses and may itself contain spaces or ")".
        name_end = stat.rindex(")")
        fields = stat[name_end + 2 :].split()
        self.pid = pid
        self.name = stat[stat.index("(") + 1 : name_end]
        self.state = fields[0]
        self.parent = int(fields[1])
        self.started = int(fields[19])
        self.resident = int(fields[21]) * PAGE


def descendants(root: int) -> list[Process]:
    processes: dict[int, Process] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                processes[int(entry)] = Process(int(entry))
            except (OSError, ValueError, IndexError):
                continue  # it exited while being read
    children: dict[int, list[Process]] = {}
    for process in processes.values():
        children.setdefault(process.parent, []).append(process)
    found: list[Process] = []
    pending = [root]
    while pending:
        for child in children.get(pending.pop(), []):
            found.append(child)
            pending.append(child.pid)
    return found


def send(pid: int, signum: int) -> bool:
    try:
        os.kill(pid, signum)
        return True
    except ProcessLookupError:
        return False


def govern(command: list[str], args: argparse.Namespace) -> int:
    limit = args.limit_bytes or memory_limit()
    high, low, large = (int(limit * share) for share in (args.high, args.low, args.large))
    child = subprocess.Popen(command)
    paused: dict[int, int] = {}  # pid -> start time, to recognise a reused pid

    def report(action: str, process_id: int, used: int, why: str) -> None:
        print(
            f"memory-governor: {action} {args.name} {process_id} ({used >> 20} MiB in use; {why})",
            file=sys.stderr,
            flush=True,
        )

    def pause(process: Process, used: int, why: str) -> None:
        if send(process.pid, signal.SIGSTOP):
            paused[process.pid] = process.started
            report("paused", process.pid, used, why)

    def release_all(*_: object) -> None:
        for pid in list(paused):
            send(pid, signal.SIGCONT)
        paused.clear()

    def forward(signum: int, _frame: object) -> None:
        release_all()
        send(child.pid, signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    try:
        while child.poll() is None:
            time.sleep(args.interval)
            tree = descendants(child.pid)
            names = {process.pid: process.name for process in tree}
            # A compiler's own child is the same program for an instant
            # between fork and exec, on its way to becoming the linker.
            # Stopped there it would stay stopped under its new name, and
            # the build would hang; only compilers Cargo started are governed.
            compilers = sorted(
                (
                    process
                    for process in tree
                    if process.name == args.name and names.get(process.parent) != args.name
                ),
                key=lambda process: process.started,
            )
            # A paused process is forgotten only once it is really gone,
            # whatever it is called by then.
            alive = {process.pid: process.started for process in tree}
            for pid, started in list(paused.items()):
                if alive.get(pid) != started:
                    del paused[pid]
            running = [process for process in compilers if process.pid not in paused]
            used = sum(process.resident for process in tree)
            large_running = [process for process in running if process.resident >= large]
            if large_running and len(running) > 1:
                # The oldest large compiler goes on alone.
                for process in running:
                    if process is not large_running[0]:
                        pause(process, used, f"{large_running[0].pid} is large")
            elif used > high and len(running) > 1:
                pause(running[-1], used, f"above {high >> 20} MiB")
            elif paused and not large_running and (used < low or not running):
                pid = min(paused, key=paused.get)
                del paused[pid]
                if send(pid, signal.SIGCONT):
                    report("resumed", pid, used, "memory is free" if running else "nothing was running")
    finally:
        release_all()
    return child.returncode if child.returncode >= 0 else 128 - child.returncode


def fraction(text: str) -> float:
    value = float(text)
    if not 0.0 < value <= 1.0:
        raise argparse.ArgumentTypeError("must be above 0 and at most 1")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--limit-bytes", type=int, help="override the detected memory limit")
    parser.add_argument("--high", type=fraction, default=0.55, help="pause above this share")
    parser.add_argument("--low", type=fraction, default=0.40, help="resume below this share")
    parser.add_argument(
        "--large", type=fraction, default=0.15,
        help="a compiler holding this share of the limit runs alone",
    )
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between checks")
    parser.add_argument("--name", default="rustc", help="process name of the compilers")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given")
    if args.low >= args.high:
        parser.error("--low must be below --high")
    return govern(command, args)


if __name__ == "__main__":
    raise SystemExit(main())
