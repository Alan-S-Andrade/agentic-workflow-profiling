#!/usr/bin/env python3
"""Measure Linux process CPU time between exec and the next exec or exit."""

import argparse
import ctypes
import errno
import json
import os
import signal
import time


PTRACE_TRACEME = 0
PTRACE_CONT = 7
PTRACE_SETOPTIONS = 0x4200
PTRACE_EVENT_EXEC = 4
PTRACE_EVENT_EXIT = 6
PTRACE_OPTIONS = 0x2 | 0x4 | 0x10 | 0x40 | 0x100000  # Fork, vfork, exec, exit, exit-kill
WAIT_TRACED = 0x40000000  # Linux __WALL also waits for tracees parented to other processes.

_libc_ptrace = ctypes.CDLL(None, use_errno=True).ptrace
_libc_ptrace.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
_libc_ptrace.restype = ctypes.c_long


def ptrace(request, pid=0, data=0):
    if _libc_ptrace(request, pid, None, data) == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def cpu_ns(pid):
    # Linux CPUCLOCK_SCHED for the whole process sums its threads, excluding children.
    return time.clock_gettime_ns((~pid << 3) | 2)


def profile(argv, output, shell_gate):
    root = os.fork()
    if root == 0:
        try:
            ptrace(PTRACE_TRACEME)
            os.kill(os.getpid(), signal.SIGSTOP)
            os.execvp(argv[0], argv)
        except OSError as exc:
            os.write(2, f"{exc}\n".encode())
            os._exit(127)

    _, status = os.waitpid(root, 0)
    if not os.WIFSTOPPED(status):
        raise RuntimeError("could not start command profiler")
    ptrace(PTRACE_SETOPTIONS, root, PTRACE_OPTIONS)
    ptrace(PTRACE_CONT, root)
    root_status = None
    seen = {root}
    processes = {}
    enabled = not shell_gate
    while True:
        try:
            pid, status = os.waitpid(-1, WAIT_TRACED)
        except ChildProcessError:
            break
        if not os.WIFSTOPPED(status):
            if pid == root:
                root_status = os.waitstatus_to_exitcode(status)
            seen.discard(pid)
            continue

        event = status >> 16
        stop = os.WSTOPSIG(status)
        start = shell_gate and not enabled and pid == root and not event and stop == signal.SIGUSR1
        if start:
            enabled = True
        if enabled and event in (PTRACE_EVENT_EXEC, PTRACE_EVENT_EXIT):
            now = cpu_ns(pid)
            previous = processes.pop(pid, None)
            if previous is not None:
                command, started = previous
                print(json.dumps({"pid": pid, "command": command,
                                  "cpu_seconds": (now - started) / 1e9}), file=output, flush=True)
            if event == PTRACE_EVENT_EXEC:
                command = os.path.basename(os.readlink(f"/proc/{pid}/exe"))
                processes[pid] = (command, now)
        deliver = 0 if event or start or (stop == signal.SIGSTOP and pid not in seen) else stop
        seen.add(pid)
        try:
            ptrace(PTRACE_CONT, pid, deliver)
        except OSError as exc:
            if exc.errno != errno.ESRCH:
                raise
    if root_status is None:
        raise RuntimeError("could not determine command exit status")
    return root_status if root_status >= 0 else 128 - root_status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--shell-gate", action="store_true",
                        help='start recording when the shell runs kill -USR1 "$$"')
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv:
        parser.error("provide a command")
    with open(args.output, "w") as output:
        return profile(argv, output, args.shell_gate)


if __name__ == "__main__":
    raise SystemExit(main())
