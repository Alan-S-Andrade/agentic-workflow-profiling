"""Capture guest exec/fork events and per-process CPU during replay tool calls."""

import json
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import time
from collections import defaultdict
from bisect import bisect_right


ROOT = Path("/results-replay")
TRACE = Path("/sys/kernel/tracing")
HEADER = re.compile(r"\[(?P<cpu>\d+)\].*?\s(?P<time>\d+\.\d+):\s(?P<event>\w+):\s(?P<body>.*)$")
INTEGER = re.compile(r"(?:^|\s)([a-z_]+)=(\d+)(?=\s|$)")
STOP = False


def stop(_signum, _frame):
    global STOP
    STOP = True


def fields(body):
    return {name: int(value) for name, value in INTEGER.findall(body)}


def process_info(pid):
    base = Path("/proc") / str(pid)
    result = {}
    for name in ('exe','cwd'):
        try:result[name]=os.readlink(base/name)
        except OSError:pass
    try:
        result["argv"] = [part.decode(errors="replace") for part in
                          (base / "cmdline").read_bytes().split(b"\0") if part]
    except OSError:
        pass
    try:
        result["cgroup"] = (base / "cgroup").read_text().strip()
    except OSError:
        pass
    try:
        result["parent_pid"] = int(next(line.split()[1] for line in
                                        (base / "status").read_text().splitlines()
                                        if line.startswith("PPid:")))
    except (OSError, StopIteration, ValueError):
        pass
    return result


def configure():
    TRACE.mkdir(parents=True, exist_ok=True)
    if not (TRACE / "events").is_dir():
        subprocess.run(["mount", "-t", "tracefs", "tracefs", str(TRACE)], check=True)
    if not (TRACE / "events/sched/sched_process_exec/enable").is_file():
        raise RuntimeError("guest kernel has no sched_process_exec tracepoint")
    (TRACE / "tracing_on").write_text("0")
    (TRACE / "events/enable").write_text("0")
    (TRACE / "trace_clock").write_text("mono")
    try:
        (TRACE / "buffer_size_kb").write_text("8192")
    except OSError:
        pass
    (TRACE / "trace").write_text("")
    for event in ("sched_process_fork", "sched_process_exec",
                  "sched_process_exit", "sched_switch"):
        if event=='sched_switch' and os.environ.get('RESULTS_EXEC_ONLY')=='1':
            continue
        (TRACE / f"events/sched/{event}/enable").write_text("1")
    (TRACE / "tracing_on").write_text("1")


def collect():
    processes = {}
    running = {}
    parsed = 0
    lost = 0
    intervals = 0
    events_path = ROOT / "process-events.jsonl"
    intervals_path = ROOT / "cpu-intervals.bin"
    interval_buffer = bytearray()

    def charge(cpu, instant):
        nonlocal intervals
        previous = running.get(cpu)
        if previous is None:
            return
        pid, since = previous
        if pid > 0 and pid != os.getpid() and instant > since:
            interval_buffer.extend(struct.pack("<IQQ", pid, since, instant))
            intervals += 1
        running[cpu] = (pid, instant)

    def emit(stream, record):
        stream.write(json.dumps(record, separators=(",", ":")) + "\n")

    def handle(line, stream):
        nonlocal parsed, lost
        match = HEADER.search(line)
        if not match:
            if "LOST" in line or "overrun" in line.lower():
                lost += 1
            return
        parsed += 1
        cpu = int(match["cpu"])
        instant = round(float(match["time"]) * 1_000_000_000)
        event = match["event"]
        body = match["body"]
        if event == "sched_switch":
            charge(cpu, instant)
            values = fields(body)
            if "next_pid" in values:
                running[cpu] = (values["next_pid"], instant)
                comm = re.search(r"(?:^|\s)next_comm=(.*?)\s+next_pid=", body)
                if comm and values["next_pid"]:
                    processes.setdefault(values["next_pid"], {"pid": values["next_pid"]})["comm"] = comm[1]
            return
        values = fields(body)
        if event == "sched_process_fork":
            pid = values.get("child_pid")
            parent = values.get("parent_pid")
            if pid is not None:
                processes.setdefault(pid, {"pid": pid})["parent_pid"] = parent
                emit(stream, {"kind": "fork", "pid": pid, "parent_pid": parent,
                              "time_ns": instant})
        elif event == "sched_process_exec":
            pid = values.get("pid")
            if pid is not None:
                filename = body.split("filename=", 1)[-1].split(" pid=", 1)[0]
                details = process_info(pid)
                processes.setdefault(pid, {"pid": pid}).update(details)
                processes[pid]["filename"] = filename
                emit(stream, {"kind": "exec", "pid": pid, "filename": filename,
                              "time_ns": instant, **details})
        elif event == "sched_process_exit":
            pid = values.get("pid")
            if pid is not None:
                emit(stream, {"kind": "exit", "pid": pid,
                              "time_ns": instant})

    fd = os.open(TRACE / "trace_pipe", os.O_RDONLY | os.O_NONBLOCK)
    buffer = b""
    stopping_since = None
    stop_ns = None
    try:
        with events_path.open("w", buffering=1) as stream, intervals_path.open("wb") as intervals_file:
            while True:
                if STOP and stopping_since is None:
                    stopping_since = time.monotonic()
                    stop_ns = time.monotonic_ns()
                    (TRACE / "tracing_on").write_text("0")
                if stopping_since is not None and time.monotonic() - stopping_since > 30:
                    break
                ready, _, _ = select.select([fd], [], [], .1)
                if not ready:
                    if stopping_since is not None:
                        break
                    continue
                try:
                    chunk = os.read(fd, 1 << 20)
                except BlockingIOError:
                    continue
                if not chunk:
                    continue
                buffer += chunk
                *lines, buffer = buffer.split(b"\n")
                for raw in lines:
                    handle(raw.decode(errors="replace"), stream)
                if len(interval_buffer) >= 1 << 20:
                    intervals_file.write(interval_buffer)
                    interval_buffer.clear()
            if stop_ns is not None:
                for cpu in tuple(running):
                    charge(cpu, stop_ns)
            if interval_buffer:
                intervals_file.write(interval_buffer)
                interval_buffer.clear()
    finally:
        os.close(fd)
        (TRACE / "tracing_on").write_text("0")
        (TRACE / "events/enable").write_text("0")
    boundaries = []
    marker_path = ROOT / "tool-boundaries.csv"
    if marker_path.is_file():
        for line in marker_path.read_text().splitlines():
            number, phase, timestamp = line.split(",")
            boundaries.append({"action": int(number), "phase": phase, "time_ns": int(timestamp)})
    starts = {item["action"]: item["time_ns"] for item in boundaries if item["phase"] == "start"}
    ends = {item["action"]: item["time_ns"] for item in boundaries if item["phase"] == "end"}
    windows = [(number, starts[number], ends[number]) for number in sorted(starts.keys() & ends.keys())]
    start_times = [item[1] for item in windows]
    cpu_by_action = defaultdict(int)
    with intervals_path.open("rb") as intervals_file:
        while block := intervals_file.read(20 * 65536):
            for pid, since, until in struct.iter_unpack("<IQQ", block):
                index = bisect_right(start_times, since) - 1
                if index < 0:
                    index = 0
                while index < len(windows) and windows[index][1] < until:
                    action, start, end = windows[index]
                    overlap = min(until, end) - max(since, start)
                    if overlap > 0:
                        cpu_by_action[(action, pid)] += overlap
                    index += 1
    intervals_path.unlink(missing_ok=True)
    return {"status": "completed", "tracer_pid": os.getpid(),
            "exec_only": os.environ.get('RESULTS_EXEC_ONLY')=='1',
            "trace_clock": "mono", "parsed_events": parsed,
            "marker_events": len(boundaries), "cpu_intervals": intervals,
            "action_windows": [{"action": number, "start_ns": start, "end_ns": end}
                               for number, start, end in windows],
            "lost_event_notices": lost,
            "processes": list(processes.values()),
            "cpu_by_action": [{"action": key[0], "pid": key[1], "cpu_ns": value}
                              for key, value in sorted(cpu_by_action.items())]}


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        configure()
        (ROOT / "process-profile-ready.json").write_text(json.dumps({"status": "ready"}))
        result = collect()
    except Exception as exc:
        result = {"status": "failed", "error": str(exc)}
        (ROOT / "process-profile-ready.json").write_text(json.dumps(result))
    (ROOT / "process-profile.json").write_text(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
