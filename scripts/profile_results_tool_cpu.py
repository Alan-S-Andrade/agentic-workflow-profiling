#!/usr/bin/env python3
"""Replay prepared results sessions offline and export per-step tool CPU."""
import argparse
import hashlib
import json
import os
import shlex
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from numa_cpu_frequency_policy import TARGET_KHZ, limits, policy_plan
from results_microvm_experiment import prepared_sessions, read_json
from run_results_microvm_replay import ROOT, materialize_disk, read_disk, run_vmm, stop_guest

WORKLOADS = ("DABstep", "mini-swe-agent", "harvey-labs", "EnterpriseOps-Gym", "terminal-bench", "tau2-bench")
GUEST = ROOT / "results_microvm_tool_cpu_guest.py"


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
    (scratch / "tool-cpu-guest.py").write_bytes(GUEST.read_bytes())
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
{python} /results-replay/tool-cpu-guest.py
sync
echo 1 > /proc/sys/kernel/sysrq
echo o > /proc/sysrq-trigger
while :; do sleep 60; done
""")
    files = ["tool-cpu-init", "tool-cpu-guest.py", "tool-cpu-plan.json"]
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
            "--disk", f"path={disk},image_type=raw", "--cpus", f"boot={args.cpus},max={args.cpus}",
            "--memory", f"size={args.memory_mib}M",
            "--console", "off", "--serial", f"file={target / 'serial.log'}",
            "--cmdline", "root=/dev/vda rootfstype=ext4 rw init=/results-replay/tool-cpu-init console=ttyS0 panic=1",
        ]
        try:
            with (target / "vmm.log").open("w") as log:
                run_vmm(command, log, target, args.timeout)
        finally:
            for name in ("tool-cpu-summary.json", "tool-cpu.jsonl"):
                content = read_disk(disk, name)
                if content:
                    (target / name).write_text(content)
    return read_session(target, plan)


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
    parser.add_argument("--resume", action="store_true", help="reuse verified sessions and retry failures")
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--timeout", type=float, default=3600)
    args = parser.parse_args()
    args.output = args.output.resolve()
    if min(args.cpus, args.memory_mib, args.timeout) <= 0:
        parser.error("CPU count, memory and timeout must be positive")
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
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("/dev/kvm must be readable and writable")
    try:
        if any(limits(policy) != (policy["target"], policy["target"]) for policy in policy_plan()):
            raise ValueError("apply the NUMA CPU frequency policy before profiling")
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    settings = {
        "cpus": args.cpus, "memory_mib": args.memory_mib,
        "numa_target_khz": {str(node): value for node, value in TARGET_KHZ.items()},
        "guest_sha256": hashlib.sha256(GUEST.read_bytes()).hexdigest(),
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
                steps = read_session(attempt, plan)
                result.update(status="completed", steps=len(steps), tool_calls=len(plan["actions"]))
            else:
                attempt = target / f"attempt-{len(list(target.glob('attempt-*'))):04d}"
                steps = run_session(args, source, plan, attempt, adapter)
                for step in steps:
                    step["workload"] = workload
                write_rows(target / "steps.jsonl", steps)
                write_json(previous, {"attempt": attempt.name, "adapter_sha256": adapter_sha})
                result.update(status="completed", steps=len(steps), tool_calls=len(plan["actions"]))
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
    if any(row["status"] != "completed" for row in coverage):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
