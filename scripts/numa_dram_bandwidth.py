#!/usr/bin/env python3
"""Sample node-wide Intel memory-controller read and write traffic on x86-64."""
import argparse
import ctypes
import json
import math
import os
import struct
import time
from contextlib import ExitStack
from pathlib import Path

from numa_cpu_frequency_policy import parse_cpu_list

EVENT_SOURCES = Path("/sys/bus/event_source/devices")
NODE_ROOT = Path("/sys/devices/system/node")
PERF_EVENT_OPEN_X86_64 = 298
PERF_FORMAT_TOTAL_TIME = 3  # PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING
PERF_FLAG_FD_CLOEXEC = 8
READ_FORMAT = struct.Struct("=QQQ")


def open_counter(pmu, cpu, event):
    formats = {label: (pmu / "format" / label).read_text().strip() for label in ("event", "umask")}
    if formats != {"event": "config:0-7", "umask": "config:8-15"}:
        raise RuntimeError(f"unsupported IMC event format for {pmu.name}: {formats}")
    fields = dict(field.split("=") for field in (pmu / "events" / event).read_text().strip().split(","))
    config = int(fields["event"], 0) | (int(fields["umask"], 0) << 8)
    scale = float((pmu / "events" / f"{event}.scale").read_text())
    unit = (pmu / "events" / f"{event}.unit").read_text().strip()
    if unit != "MiB":
        raise RuntimeError(f"unexpected {pmu.name} {event} unit: {unit}")
    # Use PERF_ATTR_SIZE_VER0 and leave all unused fields zeroed.
    attr = struct.pack("=IIQQQQQ16x", int((pmu / "type").read_text()), 64, config,
                       0, 0, PERF_FORMAT_TOTAL_TIME, 0)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    fd = libc.syscall(ctypes.c_long(PERF_EVENT_OPEN_X86_64), ctypes.c_char_p(attr),
                      ctypes.c_int(-1), ctypes.c_int(cpu), ctypes.c_int(-1),
                      ctypes.c_ulong(PERF_FLAG_FD_CLOEXEC))
    if fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, f"{pmu.name} {event} on CPU {cpu}: {os.strerror(err)}")
    return fd, scale * 1024**2


def snapshot(counters):
    values = {}
    for key, (fd, _) in counters.items():
        values[key] = READ_FORMAT.unpack(os.read(fd, READ_FORMAT.size))
    return time.monotonic(), values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=1, help="seconds between samples")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("sample interval must be positive and finite")
    if os.uname().machine != "x86_64":
        parser.error("this collector requires x86-64 Intel uncore PMUs")
    nodes = {node: parse_cpu_list((NODE_ROOT / f"node{node}" / "cpulist").read_text()) for node in (0, 1)}
    counters = {}
    try:
        with ExitStack() as stack:
            for pmu in sorted(EVENT_SOURCES.glob("uncore_imc_[0-9]*")):
                cpus = parse_cpu_list((pmu / "cpumask").read_text())
                for node, node_cpus in nodes.items():
                    representatives = cpus & node_cpus
                    if len(representatives) > 1:
                        raise RuntimeError(f"{pmu.name} exposes multiple representatives for node {node}")
                    for cpu in representatives:
                        for direction in ("read", "write"):
                            fd, scale = open_counter(pmu, cpu, f"cas_count_{direction}")
                            stack.callback(os.close, fd)
                            counters[node, pmu.name, direction] = fd, scale
            if {node for node, _pmu, _direction in counters} != nodes.keys():
                raise RuntimeError("no usable IMC read and write counters on one or both NUMA nodes")
            previous_time, previous = snapshot(counters)
            while True:
                time.sleep(args.interval)
                now, current = snapshot(counters)
                result = {"monotonic_seconds": now, "interval_seconds": now - previous_time, "nodes": {}}
                for node in nodes:
                    rates = {"read": 0.0, "write": 0.0}
                    coverage = []
                    for key, (_, scale) in counters.items():
                        if key[0] != node:
                            continue
                        count, enabled, running = (a - b for a, b in zip(current[key], previous[key]))
                        if count >= 0 and 0 < running <= enabled:
                            coverage.append(running / enabled)
                            rates[key[2]] += count * scale * enabled / running / (now - previous_time)
                    expected = sum(key[0] == node for key in counters)
                    result["nodes"][node] = {
                        "read_bytes_per_second": rates["read"] if len(coverage) == expected else None,
                        "write_bytes_per_second": rates["write"] if len(coverage) == expected else None,
                        "minimum_counter_coverage": min(coverage) if coverage else None,
                        "counters_sampled": len(coverage),
                    }
                print(json.dumps(result), flush=True)
                previous_time, previous = now, current
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
