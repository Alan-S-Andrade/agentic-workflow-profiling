#!/usr/bin/env python3
"""Replay prepared results sessions and add per-step Topdown metrics."""
import argparse
import hashlib
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from numa_cpu_frequency_policy import TARGET_KHZ, limits, policy_plan
from results_microvm_experiment import prepared_sessions, read_json
from run_results_microvm_replay import ROOT, materialize_disk, read_disk, stop_guest

WORKLOADS = ("DABstep", "mini-swe-agent", "harvey-labs", "EnterpriseOps-Gym", "terminal-bench", "tau2-bench")
GUEST = ROOT / "results_microvm_tool_topdown_guest.py"
TOPDOWN_METRICS = (
    "retiring", "bad_speculation", "frontend_bound", "backend_bound",
    "memory_bound", "core_bound",
)
MARKER = re.compile(r"__RESULTS_TOOL_TMA__(START|END)\s+(\d+)")


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def write_rows(path, rows):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")
    temporary.replace(path)


def topdown_core_for_cpu(cpu_id):
    topology = Path(f"/sys/devices/system/cpu/cpu{cpu_id}/topology")
    try:
        socket = int((topology / "physical_package_id").read_text().strip())
        core = int((topology / "core_id").read_text().strip())
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read topology for host CPU {cpu_id}") from exc
    return f"S{socket}-C{core}"


def select_sessions(trace_catalog, disk_catalogs, workloads=None, sessions=None):
    inventory = read_json(trace_catalog / "inventory.json")
    prepared = prepared_sessions(disk_catalogs)
    candidates = [row for row in inventory if row["workload"] in (workloads or WORKLOADS)
                  and row["session"] in prepared.get(row["workload"], {})]
    if sessions:
        unknown = set(sessions) - {row["session"] for row in candidates}
        if unknown:
            raise ValueError(f"no prepared disk for: {', '.join(sorted(unknown))}")
        candidates = [row for row in candidates if row["session"] in sessions]
    ids = [row["session"] for row in candidates]
    if not ids:
        raise ValueError("no matching prepared sessions")
    if len(ids) != len(set(ids)) or any(Path(s).is_absolute() or ".." in Path(s).parts for s in ids):
        raise ValueError("catalog session IDs must be distinct relative paths")
    return [(row, prepared[row["workload"]][row["session"]]) for row in candidates]


def make_plan(path):
    manifest = read_json(path)
    steps = list(dict.fromkeys(event["step"] for event in manifest["events"]))
    actions = [{"step": event["step"], "name": event["name"], "arguments": event["arguments"]}
               for event in manifest["events"] if event["kind"] == "tool"]
    for index, action in enumerate(actions, 1):
        action["action"] = index
    return {"session": manifest["session"], "trace_id": manifest["trace_id"],
            "steps": steps, "actions": actions}


def prepare_disk(source, scratch, plan, adapter):
    disk = scratch / "disk.ext4"
    materialize_disk(source.resolve(), disk)
    descriptor = json.loads(read_disk(disk, "manifest.json"))
    if (descriptor["session"], descriptor["trace_id"]) != (plan["session"], plan["trace_id"]):
        raise ValueError("prepared disk and source trace revision do not match")
    write_json(scratch / "tool-cpu-plan.json", plan)
    (scratch / "tool-cpu-topdown-guest.py").write_bytes(GUEST.read_bytes())
    python = shlex.quote(descriptor["runtime"].get("python", "/usr/bin/python3"))
    (scratch / "tool-cpu-init").write_text(f"""#!/bin/sh
mount -t proc proc /proc || true
mount -t sysfs sysfs /sys || true
mount -t devtmpfs devtmpfs /dev || true
mkdir -p /dev/pts /dev/shm /run /sys/fs/cgroup
mount -t devpts devpts /dev/pts || true
mount -t tmpfs -o mode=1777,size=64m tmpfs /dev/shm
mount -t cgroup2 none /sys/fs/cgroup
/results-replay/busybox ip link set lo up
{python} /results-replay/tool-cpu-topdown-guest.py
sync
echo 1 > /proc/sys/kernel/sysrq
echo o > /proc/sysrq-trigger
while :; do sleep 60; done
""")
    files = ["tool-cpu-init", "tool-cpu-topdown-guest.py", "tool-cpu-plan.json"]
    if adapter:
        (scratch / "tool-cpu-adapter.py").write_bytes(adapter.read_bytes())
        files.append("tool-cpu-adapter.py")
    commands = "\n".join(f"write {name} /results-replay/{name}" for name in files)
    (scratch / "debugfs.commands").write_text(
        commands + "\nset_inode_field /results-replay/tool-cpu-init mode 0100755\n"
    )
    subprocess.run(["debugfs", "-w", "-f", "debugfs.commands", str(disk)],
                   cwd=scratch, capture_output=True, check=True)
    for name in files:
        if read_disk(disk, name) != (scratch / name).read_text():
            raise RuntimeError(f"could not install {name} in the disposable disk")
    return disk


def summarize(plan, outcome, rows):
    if outcome.get("status") != "completed":
        raise ValueError(outcome.get("error", "guest did not complete"))
    if (outcome.get("session"), outcome.get("trace_id")) != (plan["session"], plan["trace_id"]):
        raise ValueError("guest result does not match planned session")
    expected = [(r["action"], r["step"], r["name"]) for r in plan["actions"]]
    actual = [(r["action"], r["step"], r["name"]) for r in rows]
    if expected != actual:
        raise ValueError(f"tool measurements do not match the ordered plan ({len(actual)}/{len(expected)})")
    steps = {step: {"session": plan["session"], "trace_id": plan["trace_id"],
                    "step": step, "tool_calls": 0, "tool_cpu_usec": 0}
             for step in plan["steps"]}
    for row in rows:
        used = row["cpu_usec"]
        if type(used) is not int or used < 0:
            raise ValueError(f"invalid CPU counter for action {row['action']}")
        step = steps[row["step"]]
        step["tool_calls"] += 1
        step["tool_cpu_usec"] += used
    for step in steps.values():
        step["tool_cpu_seconds"] = step["tool_cpu_usec"] / 1e6
    return list(steps.values())


def run_session(args, source, plan, target, adapter):
    target.mkdir(parents=True)
    with TemporaryDirectory(dir=args.output) as temporary:
        disk = prepare_disk(source, Path(temporary), plan, adapter)
        command = [
            args.hypervisor, "--kernel", str(args.kernel), "--initramfs", str(args.initramfs),
            "--disk", f"path={disk},image_type=raw", "--cpus", args.cpu_config,
            "--memory", f"size={args.memory_mib}M",
            "--console", "off", "--serial", f"file={target / 'serial.log'}",
            "--cmdline", "root=/dev/vda rootfstype=ext4 rw init=/results-replay/tool-cpu-init console=ttyS0 panic=1",
        ]
        if args.pin_cpu is not None:
            command = ["taskset", "-c", str(args.pin_cpu), *command]
        windows = []
        topdown_events_path = target / "topdown-intervals.jsonl"
        topdown_log = target / "topdown.log"
        try:
            windows, topdown_records = run_vmm_topdown(
                command, target / "serial.log", target / "vmm.log",
                topdown_events_path, topdown_log, args.toplev, args.timeout,
                args.topdown_core,
            )
        finally:
            for name in ("tool-cpu-summary.json", "tool-cpu.jsonl"):
                content = read_disk(disk, name)
                if content:
                    (target / name).write_text(content)
    steps = read_session(target, plan)
    tma_steps, tma_summary = summarize_topdown(plan, windows, topdown_records)
    if args.pin_cpu is not None:
        tma_summary["pinned_host_cpu"] = args.pin_cpu
        tma_summary["topdown_core"] = args.topdown_core
        tma_summary["topdown_scope"] = "selected physical core (including activity on its SMT sibling)"
    else:
        tma_summary["topdown_scope"] = "system wide"
    for row in steps:
        row["tma_percent"] = tma_steps.get(row["step"])
        row["tma_window_seconds"] = tma_summary["step_window_seconds"].get(str(row["step"]), 0.0)
    write_rows(target / "steps.jsonl", steps)
    write_json(target / "topdown-summary.json", tma_summary)
    return steps, tma_summary


def stop_toplev(process):
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=45)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def append_window(windows, step, start, end):
    if step is not None and end > start:
        windows.append({"step": step, "start_seconds": start, "end_seconds": end})


def run_vmm_topdown(command, serial_path, vmm_log_path, topdown_events_path,
                    topdown_log, toplev, timeout, topdown_core=None):
    """Run Toplev continuously and use guest markers to select tool-step intervals."""
    topdown_command = [
        sys.executable, str(toplev), "--level", "2", "--interval", "100",
        "--json", "--no-version", "--no-desc", "--verbose",
    ]
    if topdown_core:
        topdown_command.extend(["--core", topdown_core, "--per-core"])
    else:
        topdown_command.append("--global")
    topdown_log_stream = topdown_log.open("w")
    topdown_start = time.monotonic()
    topdown_records = []
    topdown_ready = threading.Event()

    def drain_toplev():
        for line in profiler.stderr:
            topdown_log_stream.write(line)
            topdown_log_stream.flush()
            try:
                event = json.loads(line.strip().rstrip(","))
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(event, dict) and isinstance(event.get("args"), dict):
                topdown_records.append({
                    "arrival_seconds": time.monotonic() - topdown_start,
                    "event": event,
                })
                topdown_ready.set()

    profiler = subprocess.Popen(
        topdown_command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True,
    )
    reader = threading.Thread(target=drain_toplev, daemon=True)
    reader.start()
    windows = []
    active_step = None
    active_start = None
    serial_offset = 0
    started = time.monotonic()
    vm = None
    try:
        ready_deadline = time.monotonic() + 120
        while not topdown_ready.wait(timeout=0.2):
            if profiler.poll() is not None:
                raise RuntimeError(
                    f"toplev exited before its first interval (status {profiler.returncode}); "
                    f"see {topdown_log}"
                )
            if time.monotonic() >= ready_deadline:
                raise RuntimeError(f"toplev did not produce a first interval; see {topdown_log}")
        with serial_path.open("w") as serial_log, vmm_log_path.open("w") as log:
            vm = subprocess.Popen(command, stdout=serial_log, stderr=subprocess.STDOUT)
            with serial_path.open("rb") as serial_reader:
                while vm.poll() is None:
                    serial_reader.seek(serial_offset)
                    lines = serial_reader.readlines()
                    serial_offset = serial_reader.tell()
                    for raw_line in lines:
                        line = raw_line.decode("utf-8", errors="replace")
                        match = MARKER.search(line)
                        if not match:
                            continue
                        kind, step_text = match.groups()
                        step = int(step_text)
                        now = time.monotonic() - topdown_start
                        if kind == "START":
                            if active_step is not None:
                                append_window(windows, active_step, active_start, now)
                            active_step, active_start = step, now
                        elif active_step == step:
                            append_window(windows, active_step, active_start, now)
                            active_step, active_start = None, None
                    if profiler.poll() is not None:
                        raise RuntimeError(
                            f"toplev exited during the replay (status {profiler.returncode}); "
                            f"see {topdown_log}"
                        )
                    remaining = timeout - (time.monotonic() - started)
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        vm.wait(timeout=min(0.05, remaining))
                    except subprocess.TimeoutExpired:
                        pass
                serial_reader.seek(serial_offset)
                for raw_line in serial_reader.readlines():
                    line = raw_line.decode("utf-8", errors="replace")
                    match = MARKER.search(line)
                    if match:
                        kind, step_text = match.groups()
                        now = time.monotonic() - topdown_start
                        step = int(step_text)
                        if kind == "START":
                            active_step, active_start = step, now
                        elif active_step == step:
                            append_window(windows, active_step, active_start, now)
                            active_step, active_start = None, None
            if vm.returncode:
                raise subprocess.CalledProcessError(vm.returncode, command)
    except BaseException:
        if vm is not None and vm.poll() is None:
            vm.kill()
            vm.wait()
        raise
    finally:
        if active_step is not None:
            append_window(windows, active_step, active_start, time.monotonic() - topdown_start)
        stop_toplev(profiler)
        reader.join(timeout=10)
        topdown_log_stream.close()
    write_rows(topdown_events_path, topdown_records)
    return windows, topdown_records


def metric_values(events):
    """Extract one global Level 1/2 metric set from a Toplev JSON interval."""
    values = {}
    for event in events:
        for key, value in event.get("args", {}).items():
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            normalized = re.sub(r"[^a-z]", "", key.lower())
            metric = {
                "retiring": "retiring",
                "bad_speculation": "bad_speculation",
                "badspeculation": "bad_speculation",
                "frontend_bound": "frontend_bound",
                "frontendbound": "frontend_bound",
                "backend_bound": "backend_bound",
                "backendbound": "backend_bound",
            }.get(normalized)
            if metric:
                values[metric] = float(value) * 100.0
            elif normalized.endswith("memorybound"):
                values["memory_bound"] = float(value) * 100.0
            elif normalized.endswith("corebound"):
                values["core_bound"] = float(value) * 100.0
    if "bad_speculation" not in values and all(
        key in values for key in ("retiring", "frontend_bound", "backend_bound")
    ):
        values["bad_speculation"] = max(
            0.0, 100.0 - values["retiring"] - values["frontend_bound"] - values["backend_bound"]
        )
    if "memory_bound" not in values and all(
        key in values for key in ("backend_bound", "core_bound")
    ):
        values["memory_bound"] = max(0.0, values["backend_bound"] - values["core_bound"])
    return values


def parse_topdown_intervals(records):
    grouped = {}
    offsets = []
    for record in records:
        event = record.get("event", {})
        if not isinstance(event, dict) or not isinstance(event.get("args"), dict):
            continue
        timestamp = float(event.get("ts", 0.0))
        grouped.setdefault(timestamp, []).append(event)
        # Toplev divides its perf interval timestamp by 1e6 for JSON output.
        offsets.append(float(record["arrival_seconds"]) - timestamp * 1e6)
    origin = min(offsets) if offsets else 0.0
    result = []
    for timestamp, group in sorted(grouped.items()):
        values = metric_values(group)
        if len(values) == len(TOPDOWN_METRICS):
            # Restore elapsed seconds from Toplev's JSON timestamp (see scale above).
            end = origin + timestamp * 1e6
            result.append({"start_seconds": end - 0.1, "end_seconds": end, "metrics": values})
    return result


def summarize_topdown(plan, windows, records):
    samples = parse_topdown_intervals(records)
    by_step = {}
    step_window_seconds = {}
    for window in windows:
        step_window_seconds[window["step"]] = (
            step_window_seconds.get(window["step"], 0.0)
            + window["end_seconds"] - window["start_seconds"]
        )
    eligible_steps = {step for step, duration in step_window_seconds.items() if duration >= 0.1}
    for window in windows:
        if window["step"] not in eligible_steps:
            continue
        # Use only complete 100 ms intervals contained in the tool-action window.
        selected = [sample["metrics"] for sample in samples
                    if sample["start_seconds"] >= window["start_seconds"]
                    and sample["end_seconds"] <= window["end_seconds"]]
        if not selected:
            continue
        by_step.setdefault(window["step"], []).extend(selected)
    step_metrics = {}
    for step, rows in by_step.items():
        step_metrics[step] = {
            key: sum(row[key] for row in rows) / len(rows)
            for key in TOPDOWN_METRICS
        }
    measured = list(step_metrics.values())
    summary = {
        "session": plan["session"], "trace_id": plan["trace_id"],
        "method": "toplev level 2; ignores tool steps under 100 ms; arithmetic mean of interval means per step, then equal-weight mean across measured steps",
        "steps_with_tool_actions": len({action["step"] for action in plan["actions"]}),
        "steps_ignored_under_100ms": len({action["step"] for action in plan["actions"]}) - len(eligible_steps),
        "steps_eligible": len(eligible_steps),
        "steps_measured": len(measured),
        "steps_without_tma_interval": len(eligible_steps) - len(measured),
        "step_window_seconds": {str(step): duration for step, duration in step_window_seconds.items()},
        "metrics_percent": {
            key: (sum(row[key] for row in measured) / len(measured) if measured else None)
            for key in TOPDOWN_METRICS
        },
    }
    return step_metrics, summary


def read_session(target, plan):
    outcome = read_json(target / "tool-cpu-summary.json")
    rows = [json.loads(line) for line in (target / "tool-cpu.jsonl").read_text().splitlines()] if (
        target / "tool-cpu.jsonl").is_file() else []
    return summarize(plan, outcome, rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-catalog", type=Path, required=True, help="full results inference catalog")
    parser.add_argument("--disk-catalog", type=Path, action="append", required=True, help="prepared disks, repeatable")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workload", action="append", choices=WORKLOADS)
    parser.add_argument("--session", action="append", help="profile only these exact session IDs")
    parser.add_argument("--adapter", action="append", default=[], metavar="WORKLOAD_OR_SESSION=PYTHON_FILE",
                        help="replace fixture adapter in the disposable disk; repeatable")
    parser.add_argument("--toplev", type=Path, default=Path("/home/cc/pmu-tools/toplev.py"),
                        help="pmu-tools toplev.py used for Level 1 and Level 2 metrics")
    parser.add_argument("--resume", action="store_true", help="reuse verified sessions and retry failures")
    parser.add_argument("--cpus", type=int, help="guest vCPU count (default: 2 unpinned, 1 with --pin-cpu)")
    parser.add_argument("--pin-cpu", type=int,
                        help="pin the single guest vCPU to this host logical CPU and collect its physical core")
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--timeout", type=float, default=3600)
    args = parser.parse_args()
    args.output = args.output.resolve()
    if args.memory_mib <= 0 or args.timeout <= 0 or (args.cpus is not None and args.cpus <= 0):
        parser.error("CPU count, memory and timeout must be positive")
    if args.pin_cpu is not None:
        if args.pin_cpu not in os.sched_getaffinity(0):
            parser.error(f"host CPU {args.pin_cpu} is outside this process's allowed CPU set")
        args.cpus = args.cpus if args.cpus is not None else 1
        if args.cpus != 1:
            parser.error("--pin-cpu requires exactly one guest vCPU (--cpus 1)")
        args.topdown_core = topdown_core_for_cpu(args.pin_cpu)
        args.cpu_config = f"boot=1,max=1,affinity=[0@[{args.pin_cpu}]]"
    else:
        args.cpus = args.cpus if args.cpus is not None else 2
        args.topdown_core = None
        args.cpu_config = f"boot={args.cpus},max={args.cpus}"
    try:
        adapters = {}
        for spec in args.adapter:
            owner, path = spec.split("=", 1)
            if owner in adapters or not Path(path).is_file():
                raise ValueError(f"invalid adapter: {spec}")
            adapters[owner] = Path(path).resolve()
        selected = select_sessions(args.trace_catalog, args.disk_catalog, args.workload, args.session)
        ids = [row["session"] for row, _ in selected]
        known = set(WORKLOADS) | set(ids)
        if adapters.keys() - known:
            raise ValueError(f"unknown adapter selectors: {', '.join(sorted(adapters.keys() - known))}")
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    args.hypervisor = os.environ.get("CLOUD_HYPERVISOR_BIN", str(ROOT / ".tools/cloud-hypervisor"))
    args.kernel = Path(os.environ.get("MICROVM_KERNEL", ROOT / "microvm-assets/vmlinuz"))
    args.initramfs = Path(os.environ.get("MICROVM_INITRAMFS", f"/boot/initrd.img-{os.uname().release}"))
    if any(not Path(p).is_file() for p in (args.hypervisor, args.kernel, args.initramfs)):
        parser.error("Cloud Hypervisor, kernel or initramfs is missing")
    args.toplev = args.toplev.resolve()
    if not args.toplev.is_file():
        parser.error(f"toplev.py is missing: {args.toplev}")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("/dev/kvm must be readable and writable")
    try:
        if any(limits(policy) != (policy["target"], policy["target"]) for policy in policy_plan()):
            raise ValueError("apply the NUMA CPU frequency policy before profiling")
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    settings = {
        "cpus": args.cpus, "memory_mib": args.memory_mib,
        "pinned_host_cpu": args.pin_cpu, "topdown_core": args.topdown_core,
        "numa_target_khz": {str(node): value for node, value in TARGET_KHZ.items()},
        "guest_sha256": hashlib.sha256(GUEST.read_bytes()).hexdigest(),
        "toplev_sha256": hashlib.sha256(args.toplev.read_bytes()).hexdigest(),
        "profiler_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "topdown_interval_ms": 100,
        "sessions": sorted(ids),
    }
    settings_path = args.output / "settings.json"
    if args.resume:
        if not settings_path.is_file() or read_json(settings_path) != settings:
            parser.error("resume requires the same guest settings and session selection")
    else:
        if args.output.exists():
            parser.error("use a fresh --output directory or --resume")
        args.output.mkdir(parents=True)
        write_json(settings_path, settings)
    signal.signal(signal.SIGTERM, stop_guest)
    print(f"Profiling {len(selected)} prepared sessions", flush=True)
    coverage = []
    for row, source in selected:
        workload, session = row["workload"], row["session"]
        result = {"workload": workload, "session": session}
        target = args.output / "sessions" / session
        try:
            plan = make_plan(args.trace_catalog / row["manifest"])
            if plan["session"] != session:
                raise ValueError("inventory session does not match manifest")
            previous = target / "verified.json"
            adapter = adapters.get(session, adapters.get(workload))
            adapter_sha = hashlib.sha256(adapter.read_bytes()).hexdigest() if adapter else None
            verified = read_json(previous) if previous.is_file() else None
            if verified and verified.get("adapter_sha256") == adapter_sha:
                attempt = target / verified["attempt"]
                steps_path = attempt / "steps.jsonl"
                steps = [json.loads(line) for line in steps_path.read_text().splitlines()]
                tma_summary = read_json(attempt / "topdown-summary.json")
                result.update(status="completed", steps=len(steps), tool_calls=len(plan["actions"]),
                              topdown_steps=tma_summary["steps_measured"],
                              topdown_percent=tma_summary["metrics_percent"])
            else:
                attempt = target / f"attempt-{len(list(target.glob('attempt-*'))):04d}"
                steps, tma_summary = run_session(args, source, plan, attempt, adapter)
                for step in steps:
                    step["workload"] = workload
                write_rows(target / "steps.jsonl", steps)
                write_json(target / "topdown-summary.json", tma_summary)
                write_json(previous, {"attempt": attempt.name, "adapter_sha256": adapter_sha})
                result.update(status="completed", steps=len(steps), tool_calls=len(plan["actions"]),
                              topdown_steps=tma_summary["steps_measured"],
                              topdown_percent=tma_summary["metrics_percent"])
        except InterruptedError:
            raise
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            result.update(status="failed", reason=str(exc))
        coverage.append(result)
        write_json(args.output / "coverage.json", coverage)
        print(f"{result['status']}: {session}", flush=True)
    write_rows(args.output / "steps.jsonl", (
        json.loads(line) for row in coverage if row["status"] == "completed"
        for line in (args.output / "sessions" / row["session"] / "steps.jsonl").read_text().splitlines()
    ))
    write_rows(args.output / "topdown-summaries.jsonl", (
        read_json(args.output / "sessions" / row["session"] / "topdown-summary.json")
        for row in coverage if row["status"] == "completed"
    ))
    if any(row["status"] != "completed" for row in coverage):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
