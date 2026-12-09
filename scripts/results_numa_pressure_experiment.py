#!/usr/bin/env python3
"""Replay paced results sessions under measured DRAM pressure on two NUMA nodes."""
import argparse
import json
import math
import os
import random
import shutil
import signal
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from numa_cpu_frequency_policy import limits, parse_cpu_list, policy_plan
from results_dynamic_placement import Placement, phase_profile
from results_microvm_experiment import (EXPERIMENT_VM_MEMORY_MIB, active_memory, host_memory,
                                        prepared_sessions, runner_command)
from results_resident_impact import compare_residents, read_events
from results_workload_slo import POLICY, score_run
from run_results_microvm_replay import replay_assets

NODES = Path("/sys/devices/system/node")
TIERS = (0, 1)
MIB = 1024**2
WORKLOAD_DURATION_SECONDS = {
    "DABstep": 3600,
    "EnterpriseOps-Gym": 3600,
    "mini-swe-agent": 5400,
    "tau2-bench": 5400,
    "harvey-labs": 7200,
    "terminal-bench": 7200,
}


def node_memory(node):
    values = {}
    for line in (NODES / f"node{node}/meminfo").read_text().splitlines():
        name, value = line.split(":", 1)
        values[name.split()[-1]] = int(value.split()[0]) * 1024
    total, free = values["MemTotal"], values["MemFree"]
    # Node meminfo usually has no MemAvailable. Credit clean file cache but
    # keep anonymous pages, shmem, reclaimable slab and dirty pages in use.
    clean_file = max(0, values["Active(file)"] + values["Inactive(file)"]
                     - values["Dirty"] - values["Writeback"])
    return total, max(0, total - free - clean_file)


def verify_frequencies(policies):
    for policy in policies:
        actual = limits(policy)
        if actual != (policy["target"], policy["target"]):
            raise RuntimeError(f"node {policy['node']} {policy['path'].name} has limits {actual} kHz. "
                               f"Expected {policy['target']} kHz at both limits")


def cold_start():
    """Clear reclaimable host caches before a trial on the dedicated client."""
    vmm_pids = []
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            process = comm.read_text().strip()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if process.startswith(("cloud-hyperviso", "qemu-system-")):
            vmm_pids.append(comm.parent.name)
    if vmm_pids:
        raise RuntimeError(f"cannot cold-start with VMMs still running (PIDs {', '.join(vmm_pids)})")
    os.sync()
    subprocess.run(["sudo", "-n", "sysctl", "-q", "-w", "vm.drop_caches=3"], check=True)
    fields = {"MemAvailable", "Cached", "AnonPages", "Shmem"}
    return {key: int(value.split()[0]) * 1024
            for key, value in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
            if key in fields}


def signal_guest(proc):
    if proc.poll() is None:
        proc.terminate()


def wait_guest(proc):
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def discard_private_disk(args, output_dir):
    if args.discard_private_disks:
        (output_dir / "disk.ext4").unlink(missing_ok=True)


def run_workload(args, workload, sessions, policies, should_stop, *, output_dir, control_events=None,
                 slo_seconds=None):
    output_dir.mkdir(parents=True)
    baseline = cold_start() if args.cold_start else None
    duration = args.duration_seconds or WORKLOAD_DURATION_SECONDS.get(workload, 3600)
    rng = random.Random(args.seed)
    pending = sorted(sessions.items())
    rng.shuffle(pending)
    extra = pending.pop(0) if args.resident_impact else None
    control_trigger = None
    if control_events is not None:
        control_trigger = next(row for row in control_events if row["event"] == "capacity_arrival")
        pending = list(reversed([row for row in control_events if row["event"] == "admit"
                                 and row["session"] != extra[0]]))
    active = {node: {} for node in TIERS}
    reservation = args.memory_mib * MIB
    guard = {node: int(node_memory(node)[0] * args.guard_percent / 100) for node in TIERS}
    host_guard = int(host_memory()[0] * args.guard_percent / 100)
    # Reserve space for the one intervention guest under the regular hard guards.
    resident_guard = guard.copy()
    resident_host_guard = host_guard
    if extra:
        resident_guard[1] -= reservation
        resident_host_guard -= reservation
    peak = {node: 0 for node in TIERS}
    peak_pss = {node: 0 for node in TIERS}
    admitted = {node: 0 for node in TIERS}
    admitted_at = {}
    completed = 0
    failed = []
    violations = set()
    reached = False
    triggered = False
    extra_admitted = False
    invalid_pair = False

    started = next_arrival = next_sample = time.monotonic()
    deadline = started + duration
    blocked = False
    with (output_dir / "admission.jsonl").open("x", buffering=1) as log:
        def record(event, **data):
            now = time.monotonic()
            log.write(json.dumps({"event": event, "elapsed_seconds": now - started,
                                  "monotonic_seconds": now, **data}) + "\n")

        record("start", workload=workload, duration_seconds=duration, slo_seconds=slo_seconds,
               cold_start_host_memory_bytes=baseline,
               network_delay_seconds=getattr(args, "network_delay_seconds", None),
               node_guard_bytes=guard, host_guard_bytes=host_guard, reservation_bytes=reservation,
               node_resident_guard_bytes=resident_guard, host_resident_guard_bytes=resident_host_guard,
               prefault=args.prefault, candidates=len(pending), seed=args.seed,
               node_frequency_mhz={0: args.fast_mhz, 1: args.slow_mhz})
        placement = Placement(args, slo_seconds, record) if args.dynamic_placement else None

        def launch(node, session, disk, seed, gap, *, is_extra=False):
            target = output_dir / f"session-{sum(admitted.values()):04d}"
            flags = ["--user-wait", "--seed", str(seed), "--timeout", str(duration + 60),
                     "--cpu-node", str(node), "--memory-node", str(node)]
            if args.prefault:
                flags.append("--prefault")
            if extra:
                flags.append("--log-turn-arrivals")
            if placement:
                flags.append("--managed-placement")
            flags.extend(args.shared_flags.get(session, ()))
            admitted_at[session] = time.monotonic()
            with target.with_suffix(".log").open("x") as output:
                proc = subprocess.Popen(runner_command(args, disk, target, flags), stdout=output,
                                        stderr=subprocess.STDOUT, start_new_session=True)
            active[node][session] = proc, target, reservation
            if placement:
                placement.add(session, target, seed, admitted_at[session])
            admitted[node] += 1
            record("admit", node=node, session=session, disk=str(disk), output=target.name, seed=seed,
                   next_gap_seconds=gap, extra=is_extra, admitted_at_seconds=admitted_at[session] - started,
                   node_used_bytes=used, host_used_bytes=host_used)

        try:
            while not should_stop() and time.monotonic() < deadline:
                if placement:
                    placement.reconcile(active)
                for node, guests in active.items():
                    for session, (proc, target, _reserved) in list(guests.items()):
                        status = proc.poll()
                        elapsed = time.monotonic() - admitted_at[session]
                        if slo_seconds is not None and elapsed > slo_seconds and session not in violations:
                            violations.add(session)
                            record("slo_violation", node=node, session=session, session_elapsed_seconds=elapsed,
                                   slo_seconds=slo_seconds)
                        if status is not None:
                            record("exit", node=node, session=session, returncode=status,
                                   session_elapsed_seconds=elapsed)
                            if status:
                                failed.append(session)
                            else:
                                completed += 1
                            discard_private_disk(args, target)
                            del guests[session]
                            if placement:
                                placement.remove(session)

                used = {node: node_memory(node)[1] for node in TIERS}
                _, host_used = host_memory()
                resident, reserved, ram_guests = {}, {}, {}
                for node in TIERS:
                    ram_guests[node] = active[node] if not placement else {
                        session: guest for session, guest in active[node].items()
                        if not (placement.state(session) or {}).get("spilled")}
                    resident[node], reserved[node] = active_memory(ram_guests[node])
                    peak[node] = max(peak[node], used[node])
                    peak_pss[node] = max(peak_pss[node], resident[node])
                now = time.monotonic()
                if now >= next_sample:
                    verify_frequencies(policies)
                    record("memory", node_used_bytes=used, host_used_bytes=host_used,
                           node_vmm_pss_bytes=resident,
                           node_outstanding_bytes=reserved, active={node: len(active[node]) for node in TIERS})
                    next_sample = now + 1
                at_capacity = all(resident[node] and used[node] >= resident_guard[node] - reservation
                                  for node in TIERS)
                if at_capacity and not reached:
                    reached = True
                    record("pressure_reached", node_used_bytes=used, host_used_bytes=host_used,
                           node_vmm_pss_bytes=resident)

                pressured = [node for node in TIERS if ram_guests[node] and used[node] > guard[node]]
                if not pressured and host_used > host_guard:
                    pressured = [node for node in TIERS if ram_guests[node]]
                if pressured:
                    if placement and placement.request:
                        time.sleep(0.25)
                        continue
                    node = max(pressured, key=lambda n: used[n] / guard[n])
                    session = next(reversed(ram_guests[node]))
                    proc, target, _reserved = active[node][session]
                    record("memory_guard_stop", node=node, session=session,
                           session_elapsed_seconds=time.monotonic() - admitted_at[session],
                           node_used_bytes=used, host_used_bytes=host_used)
                    signal_guest(proc)
                    wait_guest(proc)
                    discard_private_disk(args, target)
                    del active[node][session]
                    if placement:
                        placement.remove(session)
                    failed.append(session)
                    continue

                if now >= deadline or triggered:
                    time.sleep(min(0.25, max(0, deadline - time.monotonic())))
                    continue

                projected_host = host_used + sum(reserved.values()) + reservation
                projected_node = {n: used[n] + reserved[n] + reservation for n in TIERS}
                host_room = projected_host <= resident_host_guard
                nodes_with_room = [n for n in TIERS if projected_node[n] <= resident_guard[n]]
                if placement:
                    placement.tick(now, {n: guard[n] - projected_node[n] + reservation for n in TIERS},
                                   host_guard - projected_host + reservation, bool(pending), reservation)
                    if placement.request:
                        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
                        continue
                if control_trigger is not None:
                    if pending and now - started >= pending[-1]["admitted_at_seconds"]:
                        entry = pending.pop()
                        node, session = entry["node"], entry["session"]
                        if host_room and node in nodes_with_room:
                            launch(node, session, sessions[session], entry["seed"], entry["next_gap_seconds"])
                        else:
                            invalid_pair = True
                            record("matched_admission_blocked", node=node, session=session)
                elif pending and now >= next_arrival and host_room and nodes_with_room:
                    blocked = False
                    session, disk = pending.pop()
                    seed, gap = rng.getrandbits(63), rng.uniform(4, 6)
                    launch(nodes_with_room[0], session, disk, seed, gap)
                    next_arrival = time.monotonic() + gap
                elif pending and now >= next_arrival and not blocked:
                    record("memory_guard_admission_pause", node_used_bytes=used,
                           host_used_bytes=host_used, node_outstanding_bytes=reserved)
                    blocked = True

                if extra:
                    extra_fits = projected_host <= host_guard and projected_node[1] <= guard[1]
                    resident_full = (at_capacity and (not host_room or not nodes_with_room)
                                     and all((target / "memory.json").is_file() for guests in active.values()
                                             for _proc, target, _reserved in guests.values()))
                    arrival_due = (now - started >= control_trigger["elapsed_seconds"] if control_trigger else
                                   now >= next_arrival and resident_full and extra_fits)
                    if arrival_due:
                        cohort = {session: n for n in TIERS for session in active[n]}
                        triggered = True
                        record("capacity_arrival", residents=cohort, extra_session=extra[0],
                               capacity_reached=resident_full, extra_fits=extra_fits,
                               node_used_bytes=used, host_used_bytes=host_used)
                        if control_trigger is not None:
                            invalid_pair |= (bool(pending) or cohort != control_trigger["residents"]
                                             or not resident_full or not extra_fits)
                            if not invalid_pair:
                                launch(1, *extra, rng.getrandbits(63), None, is_extra=True)
                                extra_admitted = True
                time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        finally:
            cutoff = min(time.monotonic(), deadline)
            for node, guests in active.items():
                for session, (proc, _target, _reserved) in guests.items():
                    record("cutoff", node=node, session=session,
                           observed_at_seconds=cutoff - started,
                           session_elapsed_seconds=cutoff - admitted_at[session])
                    signal_guest(proc)
            for guests in active.values():
                for proc, target, _reserved in guests.values():
                    wait_guest(proc)
                    discard_private_disk(args, target)
        interrupted = should_stop()
        summary = {"workload": workload, "duration_seconds": cutoff - started,
                   "pressure_reached": reached, "node_peak_used_bytes": peak, "node_guard_bytes": guard,
                   "node_peak_vmm_pss_bytes": peak_pss,
                   "admitted_by_node": admitted, "completed_sessions": completed, "failed_sessions": failed,
                   "sessions_at_cutoff": sum(map(len, active.values())), "pending": len(pending),
                   "interrupted": interrupted, "capacity_arrival_recorded": triggered,
                   "extra_admitted": extra_admitted, "invalid_pair": invalid_pair}
        record("finish", **summary)
        (output_dir / "pressure-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    if slo_seconds is not None:
        scored = score_run(output_dir, slo_seconds)
        (output_dir / "slo-results.json").write_text(json.dumps(scored, indent=2) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, action="append", default=[])
    parser.add_argument("--trace-catalog", type=Path)
    parser.add_argument("--recorded-results", type=Path, default=Path(__file__).resolve().parents[1] / "results")
    parser.add_argument("--shared-boot", type=Path, help="boot disk for sessions with fetch setup plans")
    parser.add_argument("--fetch-setup", type=Path, help="directory of per-session fetch setup plans")
    parser.add_argument("--dynamic-placement", action="store_true")
    parser.add_argument("--bandwidth-log", type=Path, help="live NUMA DRAM bandwidth JSONL log")
    parser.add_argument("--bandwidth-limit-bytes", type=float, default=1_250_000,
                        help="maximum node-wide bytes/s for remote compute (default: 10 Mbit/s)")
    parser.add_argument("--workload", action="append",
                        help="run these workloads in order (default: all catalog workloads, alphabetically)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inference-endpoint", default=os.environ.get("RESULTS_INFERENCE_ENDPOINT"))
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=EXPERIMENT_VM_MEMORY_MIB)
    parser.add_argument("--guard-percent", type=float, default=90)
    parser.add_argument("--slo-policy", type=Path, default=POLICY, help="workload SLO thresholds in seconds")
    parser.add_argument("--duration-seconds", type=float,
                        help="override the workload-specific time budgets for every selected workload")
    parser.add_argument("--resident-impact", action="store_true",
                        help="run matched control and one-extra-session trials at resident capacity")
    parser.add_argument("--discard-private-disks", action="store_true",
                        help="delete each run's private disk after its replay runner exits and collects logs")
    parser.add_argument("--fast-mhz", type=int, default=2400)
    parser.add_argument("--slow-mhz", type=int, default=1600)
    parser.add_argument("--prefault", action="store_true", help="populate each guest's configured RAM at boot")
    parser.add_argument("--cold-start", action="store_true",
                        help="check for leftover VMMs and drop reclaimable host caches before each trial")
    args = parser.parse_args()
    if not args.inference_endpoint:
        parser.error("set --inference-endpoint or RESULTS_INFERENCE_ENDPOINT")
    if args.dynamic_placement and (not args.trace_catalog or not args.bandwidth_log or args.resident_impact):
        parser.error("dynamic placement requires --trace-catalog and --bandwidth-log and runs separately from --resident-impact")
    if bool(args.shared_boot) != bool(args.fetch_setup) or (args.shared_boot and not args.trace_catalog):
        parser.error("shared boot requires --shared-boot, --fetch-setup, and --trace-catalog")
    if not math.isfinite(args.bandwidth_limit_bytes) or args.bandwidth_limit_bytes < 0:
        parser.error("bandwidth limit must be finite and nonnegative")
    if not 0 < args.slow_mhz < args.fast_mhz:
        parser.error("node 0 must have a higher fixed frequency than node 1")
    if (min(args.cpus, args.memory_mib) <= 0 or not 0 < args.guard_percent < 100
            or (args.duration_seconds is not None and
                (not math.isfinite(args.duration_seconds) or args.duration_seconds <= 0))):
        parser.error("CPU count, RAM and duration must be positive, and guard percent must be between 0 and 100")
    try:
        for catalog in args.catalog:
            if not catalog.is_dir():
                raise ValueError(f"missing catalog directory: {catalog}")
        workloads = prepared_sessions(args.catalog)
        args.shared_flags = {}
        manifests = {}
        if args.trace_catalog:
            for row in json.loads((args.trace_catalog / "inventory.json").read_text()):
                session = row["session"]
                manifest = args.trace_catalog / row["manifest"]
                manifests[session] = manifest
                if args.shared_boot and (not args.workload or row["workload"] in args.workload):
                    trace_id = json.loads(manifest.read_text())["trace_id"]
                    setup = args.fetch_setup / row["workload"] / trace_id
                    if (setup / "fetch-manifest.json").is_file() and (setup / "setup.sh").is_file():
                        sessions = workloads.setdefault(row["workload"], {})
                        if session not in sessions:
                            sessions[session] = args.shared_boot.resolve()
                            args.shared_flags[session] = ["--session-manifest", str(manifest),
                                                          "--setup-script", str(setup / "setup.sh"),
                                                          "--fetch-manifest", str(setup / "fetch-manifest.json")]
        if args.shared_boot and not args.shared_boot.is_file():
            raise ValueError(f"missing shared boot disk: {args.shared_boot}")
        selected = list(dict.fromkeys(args.workload)) if args.workload else sorted(workloads)
        if not selected:
            raise ValueError("no prepared replay disks found")
        slos = json.loads(args.slo_policy.read_text())["workloads"]
        for workload in selected:
            if workload not in workloads:
                raise ValueError(f"no prepared replay disks found for {workload}")
            if workload in slos:
                slo = slos[workload]["slo_seconds"]
                if not math.isfinite(slo) or slo <= 0:
                    raise ValueError(f"invalid SLO for {workload}")
            elif args.dynamic_placement:
                raise ValueError(f"no workload SLO for {workload}")
            if args.resident_impact and len(workloads[workload]) < 3:
                raise ValueError(f"{workload} needs two resident traces and one extra trace for an impact trial")
        if not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise RuntimeError("/dev/kvm must be readable and writable")
        replay_assets()
        for program in ("taskset", "numactl"):
            if not shutil.which(program):
                raise RuntimeError(f"{program} is required for NUMA placement")
        allowed = os.sched_getaffinity(0)
        args.phase_profiles = {}
        if args.dynamic_placement:
            if not args.bandwidth_log.is_file():
                raise ValueError(f"start the NUMA bandwidth collector first: {args.bandwidth_log}")
            endpoint = urlsplit(args.inference_endpoint)
            health_url = endpoint._replace(path="/healthz", query="", fragment="").geturl()
            with build_opener(ProxyHandler({})).open(health_url, timeout=10) as health:
                service = json.load(health)
            if not service.get("recorded_step_pacing"):
                raise ValueError("restart the Results inference server with the recorded-step pacing protocol")
            network_delay = service.get("network_delay_seconds", 0.0)
            if not math.isfinite(network_delay) or network_delay < 0:
                raise ValueError("inference server reported an invalid network delay")
            args.network_delay_seconds = network_delay
            args.phase_profiles = {session: phase_profile(manifests[session], args.recorded_results, network_delay)
                                   for workload in selected for session in workloads[workload]}
            args.fast_cpu_labels = {f"cpu{cpu}" for cpu in allowed & parse_cpu_list(
                (NODES / "node0/cpulist").read_text())}
        for node in TIERS:
            if not (allowed & parse_cpu_list((NODES / f"node{node}/cpulist").read_text())):
                raise RuntimeError(f"no allowed CPUs on NUMA node {node}")
        policies = policy_plan({0: args.fast_mhz * 1000, 1: args.slow_mhz * 1000})
        verify_frequencies(policies)
        for node in TIERS:
            subprocess.run(["numactl", f"--membind={node}", "true"], check=True)
        args.output.mkdir(parents=True)
        interrupted = False

        def stop(_signum, _frame):
            nonlocal interrupted
            interrupted = True

        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, stop)

        failed = False
        for workload in selected:
            if interrupted:
                break
            output_dir = args.output / workload
            slo_seconds = slos.get(workload, {}).get("slo_seconds")
            if not args.resident_impact:
                summary = run_workload(args, workload, workloads[workload], policies, lambda: interrupted,
                                       output_dir=output_dir, slo_seconds=slo_seconds)
                failed |= not summary["pressure_reached"] or bool(summary["failed_sessions"])
                continue
            control_dir = output_dir / "control"
            treatment_dir = output_dir / "extra-arrival"
            control = run_workload(args, workload, workloads[workload], policies, lambda: interrupted,
                                   output_dir=control_dir, slo_seconds=slo_seconds)
            treatment = None
            if not interrupted and control["capacity_arrival_recorded"] and not control["failed_sessions"]:
                treatment = run_workload(args, workload, workloads[workload], policies, lambda: interrupted,
                                         output_dir=treatment_dir, control_events=read_events(control_dir),
                                         slo_seconds=slo_seconds)
            failed |= not compare_residents(output_dir, control, treatment, slo_seconds=slo_seconds)
            if treatment is not None:
                failed |= bool(treatment["failed_sessions"])
        return interrupted or failed
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
