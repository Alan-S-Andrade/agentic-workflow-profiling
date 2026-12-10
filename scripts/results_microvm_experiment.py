#!/usr/bin/env python3
"""Profile prepared replay disks and run an hour of one workload."""
import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

RUNNER = Path(__file__).with_name("run_results_microvm_replay.py")
GIB = 1024**3
EXPERIMENT_VM_MEMORY_MIB = 2048
EXPERIMENT_VM_RESERVATION_BYTES = EXPERIMENT_VM_MEMORY_MIB * 1024**2
HOST_BUDGET_BYTES = 186 * GIB
GUARD_BYTES = HOST_BUDGET_BYTES * 9 // 10


def read_json(path):
    return json.loads(path.read_text())


def host_memory():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable"):
            info[key] = int(value.split()[0]) * 1024
    return info["MemTotal"], info["MemTotal"] - info["MemAvailable"]


def replay_disk(manifest):
    raw = manifest.with_name("disk.ext4")
    return raw if raw.is_file() else raw.with_suffix(".ext4.zst")


def prepared_sessions(catalogs):
    workloads = {}
    for catalog in catalogs:
        inventory = catalog / "inventory.json"
        if inventory.is_file():
            entries = ((row, catalog / row["manifest"]) for row in read_json(inventory)
                       if row["status"] == "built")
        else:
            entries = ((read_json(manifest), manifest) for manifest in sorted(catalog.rglob("manifest.json"))
                       if replay_disk(manifest).is_file())
        for row, manifest in entries:
            disk = replay_disk(manifest)
            if disk.is_file():
                workloads.setdefault(row["workload"], {}).setdefault(row["session"], disk)
    return workloads


def runner_command(args, disk, output, flags):
    command = [sys.executable, str(RUNNER), str(disk), "--output", str(output),
               "--cpus", str(args.cpus), "--memory-mib", str(args.memory_mib), *flags]
    if args.inference_endpoint:
        command.extend(["--inference-endpoint", args.inference_endpoint])
    return command


def profile(args, workloads, rng):
    report = {"seed": args.seed, "cpus": args.cpus, "memory_mib": args.memory_mib,
              "host_budget_bytes": HOST_BUDGET_BYTES, "guard_bytes": GUARD_BYTES,
              "workloads": {}}
    for workload, sessions in sorted(workloads.items()):
        session, disk = rng.choice(list(sessions.items()))
        target = args.output / workload
        subprocess.run(runner_command(args, disk, target, ["--profile-first-turn"]), check=True)
        summary = read_json(target / "summary.json")
        if not summary.get("first_turn_profile"):
            raise RuntimeError(f"{session}: rebuild this disk to enable first-turn profiling")
        peak = read_json(target / "memory.json")["peak_bytes"]
        report["workloads"][workload] = {
            "session": session, "candidates": len(sessions), "peak_bytes": peak,
        }
        (args.output / "profiles.json").write_text(json.dumps(report, indent=2) + "\n")


def active_memory(active):
    resident_total = reserved = 0
    for _proc, output, reservation in active.values():
        try:
            resident = read_json(output / "memory.json")["resident_bytes"]
        except FileNotFoundError:
            resident = 0
        resident_total += resident
        reserved += max(0, reservation - resident)
    return resident_total, reserved


def run(args, sessions, rng):
    reservation = EXPERIMENT_VM_RESERVATION_BYTES
    total, _ = host_memory()
    if total < HOST_BUDGET_BYTES:
        raise ValueError("host reports less than the configured 186 GiB RAM budget")
    pending = sorted(sessions.items())
    rng.shuffle(pending)
    active = {}
    failed = []
    launched = 0
    blocked = False
    started = time.monotonic()
    deadline = started + args.duration_seconds
    next_arrival = started
    with (args.output / "admission.jsonl").open("w", buffering=1) as log:
        def record(event, **data):
            log.write(json.dumps({"event": event, "elapsed_seconds": time.monotonic() - started, **data}) + "\n")

        record("start", workload=args.workload, budget_bytes=HOST_BUDGET_BYTES,
               guard_bytes=GUARD_BYTES, reservation_bytes=reservation, candidates=len(pending), seed=args.seed)
        try:
            while time.monotonic() < deadline:
                for session, (proc, _target, _reserve) in list(active.items()):
                    status = proc.poll()
                    if status is not None:
                        record("exit", session=session, returncode=status)
                        if status:
                            failed.append(session)
                        del active[session]
                _, used = host_memory()
                _, reserved = active_memory(active)
                projected = used + reserved + reservation
                if used >= GUARD_BYTES and active:
                    session = next(reversed(active))
                    proc = active[session][0]
                    if proc.poll() is None:
                        record("memory_guard_stop", session=session, used_bytes=used)
                        proc.terminate()
                        proc.wait()
                        del active[session]
                        failed.append(session)
                    continue
                if pending and time.monotonic() >= next_arrival:
                    if projected > GUARD_BYTES:
                        if not blocked:
                            record("memory_guard_admission_pause", used_bytes=used, projected_bytes=projected)
                        blocked = True
                    else:
                        blocked = False
                        session, disk = pending.pop()
                        target = args.output / f"session-{launched:04d}"
                        command = runner_command(
                            args, disk, target,
                            ["--user-wait", "--seed", str(rng.getrandbits(63)),
                             "--timeout", str(args.duration_seconds + 60)],
                        )
                        with (args.output / f"session-{launched:04d}.log").open("w") as output:
                            proc = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
                        active[session] = proc, target, reservation
                        launched += 1
                        gap = rng.uniform(4, 6)
                        record("admit", session=session, output=target.name, used_bytes=used,
                               projected_bytes=projected, next_gap_seconds=gap)
                        next_arrival = time.monotonic() + gap
                now = time.monotonic()
                wake_at = min(deadline, now + 0.25)
                if pending and next_arrival > now:
                    wake_at = min(wake_at, next_arrival)
                time.sleep(max(0, wake_at - now))
        finally:
            for session, (proc, _target, _reserve) in active.items():
                if proc.poll() is None:
                    record("cutoff", session=session)
                    proc.terminate()
            for proc, _target, _reserve in active.values():
                proc.wait()
        record("finish", admitted=launched, failed=failed, pending=len(pending))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("profile", "run"))
    parser.add_argument("--catalog", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workload")
    parser.add_argument("--profiles", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=EXPERIMENT_VM_MEMORY_MIB,
                        help="guest memory for profiling; experiments use 2048 MiB")
    parser.add_argument("--inference-endpoint", default=os.environ.get("RESULTS_INFERENCE_ENDPOINT"))
    parser.add_argument("--duration-seconds", type=float, default=3600)
    args = parser.parse_args()
    if not args.inference_endpoint:
        parser.error("set --inference-endpoint or RESULTS_INFERENCE_ENDPOINT to the results server")
    if min(args.cpus, args.memory_mib, args.duration_seconds) <= 0:
        parser.error("CPU count, memory and experiment duration must be positive")
    workloads = prepared_sessions(args.catalog)
    if not workloads:
        parser.error("no built disks found in the catalogs")
    if args.mode == "run":
        if args.workload not in workloads:
            parser.error("run requires one workload with built disks")
        if args.memory_mib != EXPERIMENT_VM_MEMORY_MIB:
            parser.error("experiments use 2048 MiB per guest")
    args.output.mkdir(parents=True)
    rng = random.Random(args.seed)
    if args.mode == "profile":
        profile(args, workloads, rng)
    else:
        run(args, workloads[args.workload], rng)


if __name__ == "__main__":
    main()
