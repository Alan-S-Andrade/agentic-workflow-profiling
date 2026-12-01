#!/usr/bin/env python3
"""Compare YIG placement policies under RAM pressure and against an unloaded control."""
import argparse
import ipaddress
import json
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import swebench_microvm_scale_experiment as scale
from microvm_disk_tier import api as disk_vm_api, restore_to_node1, spill_to_disk
from microvm_lru_tiering import residency
from numa_cpu_frequency_policy import policy_plan, limits
from plot_reactive_session_cdf import METRICS, percentiles, plot_case_slo_cdfs, plot_comparison
from reactive_tier_controller import PLACEMENTS as CASES, run_tiered_case
from reactive_slo_forecast import trace_profiles


PRIORITY = {"waiting_user": 0, "waiting_inference": 1, "tool_start": 2}
CPU_SAMPLES = "node-cpu-samples.jsonl"
AZURE_ARRIVAL_REFERENCE = (
    "https://github.com/Azure/AzurePublicDataset/blob/master/GitHubCopilotCodingAgentDataset2026.md"
)
AZURE_SAMPLE_MEAN_GAP_SECONDS = 7 * 86400 / 301_000


def tier_arrival_plan(args, count):
    if args.tier_arrival_schedule:
        schedule = scale.load_admission_schedule(args.tier_arrival_schedule, count)
        source_offsets = [float(row["launch_offset_seconds"]) for row in schedule["sessions"]]
        gaps = [end - start for start, end in zip(source_offsets, source_offsets[1:])]
        model = {"kind": "supplied_schedule", "source_url": schedule.get("source_url"),
                 "gap_definition": schedule.get("gap_definition")}
    else:
        rng = random.Random(args.seed)
        gaps = [rng.expovariate(1 / args.arrival_mean_gap_seconds) for _ in range(count - 1)]
        model = {"kind": "synthetic_exponential", "source_url": AZURE_ARRIVAL_REFERENCE,
                 "gap_definition": "seeded draws using a configurable pre-compression mean",
                 "mean_gap_seconds_before_compression": args.arrival_mean_gap_seconds,
                 "reference": "Azure release sample density: about 301000 sessions in seven days"}

    offsets = [0.0]
    for index, gap in enumerate(gaps, 1):
        delay = args.arrival_log_scale * math.log1p(gap)
        if index < args.baseline_sessions:
            delay = max(0.2, delay)
        offsets.append(offsets[-1] + delay)
    return offsets, model


def select_guest_subnet(requested):
    routes = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "show", "table", "all"]))
    occupied = [ipaddress.IPv4Network(route["dst"], strict=False)
                for route in routes if route.get("dst") not in (None, "default")]
    candidates = ([ipaddress.IPv4Network(requested)] if requested else
                  ipaddress.IPv4Network("10.250.0.0/16").subnets(new_prefix=24))
    for subnet in candidates:
        if not any(subnet.overlaps(route) for route in occupied):
            return str(subnet)
    raise ValueError(f"guest subnet {requested or 'pool 10.250.0.0/16'} overlaps existing host routes")


@contextmanager
def sample_node_cpu(path, node_cpus, interval):
    """Sample host CPU counters independently of guest admission and migration."""
    stop = threading.Event()
    errors = []
    with path.open("w", buffering=1) as stream:
        start_at, started = time.time(), time.monotonic()
        _, _, previous = scale.host_cpu_ticks()

        def collect():
            nonlocal start_at, started, previous
            sampled_at, sampled = time.time(), time.monotonic()
            _, _, current = scale.host_cpu_ticks()
            nodes = {}
            for node, cpus in node_cpus.items():
                total = idle = count = 0
                for cpu in cpus:
                    name = f"cpu{cpu}"
                    if name not in previous or name not in current:
                        continue
                    delta = current[name]["total_ticks"] - previous[name]["total_ticks"]
                    idle_delta = current[name]["idle_ticks"] - previous[name]["idle_ticks"]
                    if delta < 0 or not 0 <= idle_delta <= delta:
                        continue
                    total += delta
                    idle += idle_delta
                    count += 1
                nodes[node] = {"sampled_logical_cpus": count, "busy_ticks": total - idle,
                               "total_ticks": total,
                               "utilization_percent": 100 * (total - idle) / total if total else None}
            stream.write(json.dumps({"interval_started_at": start_at, "timestamp": sampled_at,
                                     "interval_seconds": sampled - started, "nodes": nodes}) + "\n")
            start_at, started, previous = sampled_at, sampled, current

        def monitor():
            try:
                while not stop.wait(interval):
                    collect()
                collect()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=monitor, name="node-cpu-sampler")
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
        if errors:
            raise RuntimeError(f"CPU sampling failed for {path}") from errors[0]


def events(vm):
    try:
        telemetry = vm.telemetry_path.read_bytes()
    except FileNotFoundError:
        return []
    return [row for marker, row in scale.decode_guest_telemetry(telemetry)
            if marker == "REACTIVE_EVENT" and row is not None]


def victim_at_arrival(vms, states):
    candidates = []
    for vm in vms:
        if vm.done():
            continue
        phase = states[vm.session]["phase"]
        if phase is not None:
            last_used = states[vm.session]["last_activity_at"]
            candidates.append((PRIORITY[phase], last_used, vm.session, vm, phase))
    if not candidates:
        raise RuntimeError("no live baseline sandbox has a recorded phase at arrival")
    _, last_used, _, vm, phase = min(candidates)
    return vm, phase, last_used


def summarize(rows, slo):
    durations = sorted(row["seconds"] for row in rows)
    result = {"tools": len(rows), "failed_tools": sum(row["returncode"] != 0 for row in rows),
              "p95_seconds": durations[math.ceil(0.95 * len(durations)) - 1] if durations else None}
    if slo is not None:
        result["slo_seconds"] = slo
        result["slo_misses"] = sum(duration > slo for duration in durations)
    return result


def session_slo_counts(sessions, baseline_count, deadline):
    baseline_met = sum(row["vm_launch_to_completion_seconds"] <= deadline
                       for row in sessions if row["session"] <= baseline_count)
    incoming_met = sum(row["vm_launch_to_completion_seconds"] <= deadline
                       for row in sessions if row["session"] > baseline_count)
    total_met = baseline_met + incoming_met
    return {"deadline_seconds": deadline, "metric": "vm_launch_to_completion_seconds",
            "sessions_tested": len(sessions), "sessions_met": total_met,
            "sessions_missed": len(sessions) - total_met,
            "baseline_sessions_met": baseline_met, "incoming_sessions_met": incoming_met,
            "net_sessions_vs_nominal_baseline": total_met - baseline_count}


def run_case(path, case, ids, args, cpus, rootfs, kernel, initramfs):
    cpu_node, memory_node = CASES.get(case, (0, 0))
    baseline_count = len(ids) if case == "baseline" else len(ids) - 1
    sessions = list(range(1, len(ids) + 1))
    vms = []
    arrival = None
    migration = None
    release = None
    arrival_states = None
    memory_at_arrival = None
    network = scale.StageNetwork(args.network_subnet, args.inference_endpoint, None,
                                 os.getpid(), sessions)
    gate = None
    wake_gate = None
    disk_tier = None

    def check_memory():
        if scale.swap_bytes():
            raise RuntimeError("host swap became enabled")
        for node in (0, 1):
            total, used = scale.numa_node_memory_bytes(node)
            if used >= total * args.memory_threshold_percent / 100:
                raise RuntimeError(f"node {node} reached the memory guard ({used / 2**30:.2f} GiB)")

    def launch(session, cpu, memory):
        check_memory()
        vm = scale.VM(path, session, {"instance_id": ids[session - 1]}, args.guest_memory_mib,
                      False, numa_node=memory, replay_inference_latency=True)
        vms.append(vm)
        vm.prepare_cgroup()
        if (vm.cgroup / "memory.swap.max").read_text().strip() != "0":
            raise RuntimeError("VM swap limit was not set to zero")
        vm.start(rootfs, kernel, initramfs, network.config(session), args.inference_endpoint,
                 scale.artifact_url(args.inference_endpoint, vm.manifest["instance_id"]),
                 120.0, args.max_turns, reactive_gate=gate.url, reactive_cpus=cpus[cpu],
                 idle_every=args.idle_every, idle_seconds=args.idle_seconds,
                 reactive_wake_gate=wake_gate.url if wake_gate else None,
                 local_artifact=args.local_artifacts.get(vm.manifest["instance_id"]))
        return vm

    def wait_until(predicate, timeout, description):
        deadline = time.monotonic() + timeout
        while True:
            check_memory()
            for vm in vms:
                if vm.done() and not vm.replay_complete():
                    error = vm.replay_error()
                    serial = vm.vm_dir / "serial.log"
                    if not error and serial.exists():
                        log = serial.read_text(errors="replace")
                        if "ARTIFACT_FETCH_FAILED" in log:
                            detail = next((line for line in reversed(log.splitlines())
                                           if "Error:" in line), "artifact did not load")
                            error = f"SWE-bench artifact fetch failed: {detail}"
                    raise RuntimeError(f"VM {vm.session} exited early: {error or 'inspect startup logs'} "
                                       f"(serial: {serial}, VMM: {vm.vm_dir / 'vmm.stdout'})")
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"timed out waiting for {description}")
            time.sleep(0.2)

    try:
        network.setup()
        gate = scale.WorkflowStartGate(network.gateway_ip, sessions, polling=True)
        if args.disk_tier_smoke:
            wake_gate = scale.WorkflowStartGate(network.gateway_ip, sessions, polling=True)
        boot_deadlines = {}
        first_launch = time.monotonic()
        for session in sessions[:baseline_count]:
            node = 1 if args.disk_tier_smoke else 0
            launch(session, node, node)
            boot_deadlines[session] = time.monotonic() + args.boot_timeout
            next_launch = time.monotonic() + args.baseline_launch_gap_seconds
            if session < baseline_count and args.baseline_launch_gap_seconds:
                wait_until(lambda: time.monotonic() >= next_launch,
                           args.baseline_launch_gap_seconds + 2, "next baseline launch")
        launch_span = time.monotonic() - first_launch

        def baseline_ready():
            pending = set(boot_deadlines).difference(gate.arrived)
            expired = [session for session in sorted(pending)
                       if time.monotonic() >= boot_deadlines[session]]
            if expired:
                raise RuntimeError(f"baseline sandboxes timed out before reaching the replay gate: {expired}")
            return not pending

        print(f"{case}: launched {baseline_count} baseline sandboxes in {launch_span:.1f}s; "
              "waiting at the replay gate", flush=True)
        wait_until(baseline_ready, args.boot_timeout + 1, "all baseline sandboxes to load")
        loaded_memory = {node: dict(zip(("total_bytes", "used_bytes"),
                                        scale.numa_node_memory_bytes(node))) for node in (0, 1)}
        release = time.time()
        gate.released.set()
        print(f"{case}: all {baseline_count} baseline sandboxes ready; released replay", flush=True)
        if args.disk_tier_smoke:
            vm = vms[0]
            wait_until(lambda: vm.session in wake_gate.arrived, args.replay_timeout, "first idle user turn")
            checkpoint = path / "disk-checkpoint"
            before_pid = vm.proc.pid
            print("Checkpointing the idle node 1 VM", flush=True)
            disk_tier = spill_to_disk(vm, checkpoint, args.boot_timeout)
            if not vm.done() or vm.cgroup.exists():
                raise RuntimeError("the original VMM or its memory cgroup remained after checkpoint")
            disk_tier["original_pid"] = before_pid
            time.sleep(args.idle_seconds)
            disk_tier["wake_requested_at"] = time.time()
            print("Restoring the VM on node 1", flush=True)
            disk_tier.update(restore_to_node1(vm, checkpoint, cpus[1], args.boot_timeout))
            (path / "disk-tier.json").write_text(json.dumps(disk_tier, indent=2) + "\n")
            check_memory()
            disk_vm_api(vm, "resume")
            wake_gate.released.set()
            disk_tier["wake_released_at"] = time.time()
            (path / "disk-tier.json").write_text(json.dumps(disk_tier, indent=2) + "\n")
            wait_until(lambda: any(row["kind"] == "waiting_inference" for row in events(vm)),
                       args.boot_timeout, "restored guest to resume replay")
            disk_tier["replay_observed_at"] = time.time()
        elif case != "baseline":
            due = time.monotonic() + args.arrival_delay
            wait_until(lambda: time.monotonic() >= due, args.arrival_delay + 2, "incoming session")
            arrival = time.time()
            snapshot = {vm.session: events(vm) for vm in vms}
            if any(vm.done() or vm.replay_complete() for vm in vms):
                raise RuntimeError("a baseline sandbox finished before arrival; reduce --arrival-delay")
            memory_at_arrival = {node: dict(zip(("total_bytes", "used_bytes"),
                                                scale.numa_node_memory_bytes(node))) for node in (0, 1)}
            arrival_states = {}
            for vm in vms:
                history = [row for row in snapshot[vm.session] if row["timestamp"] <= arrival]
                phase = next((row["kind"] for row in reversed(history) if row["kind"] in PRIORITY), None)
                arrival_states[vm.session] = {
                    "phase": phase, "last_activity_at": history[-1]["timestamp"] if history else None}
            if case == "demote":
                victim, phase, last_used = victim_at_arrival(vms, arrival_states)
                pid = victim.proc.pid
                before = residency(pid)
                total, used = scale.numa_node_memory_bytes(1)
                if used + before.get(0, 0) >= total * args.memory_threshold_percent / 100:
                    raise RuntimeError("node 1 lacks headroom to demote the selected sandbox")
                started = time.time()
                # Keep the victim's CPU affinity and move its allowed memory node.
                (victim.cgroup / "cpuset.mems").write_text("1")
                finished = time.time()
                after = residency(pid)
                migration = {"victim": victim.session, "phase": phase, "last_used_at": last_used,
                             "started_at": started, "finished_at": finished,
                             "seconds": finished - started, "resident_bytes_before": before,
                             "resident_bytes_after": after}
                (path / "migration.json").write_text(json.dumps(migration, indent=2) + "\n")
                if ((victim.cgroup / "cpuset.mems.effective").read_text().strip() != "1"
                        or after.get(1, 0) <= before.get(1, 0)
                        or after.get(0, 0) >= before.get(0, 0)):
                    raise RuntimeError("demotion did not move resident memory to node 1")
            launch(sessions[-1], cpu_node, memory_node)
        wait_until(lambda: all(vm.done() for vm in vms), args.replay_timeout, "trace completion")
        if disk_tier is not None:
            restored_events = events(vm)
            if not any(row["kind"] == "restored_workspace_verified" for row in restored_events):
                raise RuntimeError("restored guest did not verify its tmpfs workspace")
            first_turn = next(row for row in restored_events if row["kind"] == "waiting_inference")
            disk_tier["first_resumed_turn"] = first_turn["turn"]
            disk_tier["workspace_verified"] = True
            disk_tier["wake_to_replay_seconds"] = disk_tier["replay_observed_at"] - disk_tier["wake_requested_at"]
            disk_tier["completion_observed_at"] = time.time()
            telemetry = vm.telemetry_path
            prior = telemetry.with_name(f"{telemetry.stem}-before-restore.log")
            telemetry.write_bytes(prior.read_bytes() + telemetry.read_bytes())
            (path / "disk-tier.json").write_text(json.dumps(disk_tier, indent=2) + "\n")
        finished_sessions = []
        for vm in vms:
            if not vm.replay_complete():
                raise RuntimeError(f"VM {vm.session} did not finish replay")
            turn_rows = vm.read_jsonl("/replay/guest-turns.jsonl")
            if not turn_rows:
                raise RuntimeError(f"VM {vm.session} has no completed replay turns")
            finished_at = (disk_tier["completion_observed_at"] if disk_tier is not None else
                           max(row["finished_at"] for row in turn_rows))
            launched_at = json.loads((vm.vm_dir / "sandbox.json").read_text())["launched_at"]
            requested_at = arrival if vm.session > baseline_count else release
            finished_sessions.append({"session": vm.session, "instance_id": vm.manifest["instance_id"],
                                      "requested_at": requested_at, "vm_launched_at": launched_at,
                                      "replay_finished_at": finished_at,
                                      "end_to_end_seconds": finished_at - requested_at,
                                      "vm_launch_to_completion_seconds": finished_at - launched_at})
        tools = []
        for vm in vms:
            for row in events(vm):
                if row["kind"] == "tool_done":
                    tools.append({**row, "session": vm.session, "instance_id": vm.manifest["instance_id"],
                                  "seconds": row["finished_at"] - row["started_at"]})
        incoming = [row for row in tools if arrival is not None and row["session"] == sessions[-1]]
        baseline_after = [row for row in tools if arrival is None or
                          (row["session"] <= baseline_count and row["finished_at"] >= arrival)]
        result = {"case": case, "baseline_released_at": release, "arrival_at": arrival,
                  "baseline_launch_span_seconds": launch_span,
                  "baseline_ready_at": {session: gate.started_at[session] for session in boot_deadlines},
                  "memory_at_arrival": memory_at_arrival,
                  "node_cpu_samples_file": CPU_SAMPLES,
                  "memory_at_baseline_release": loaded_memory,
                  "baseline_states_at_arrival": arrival_states,
                  "migration": migration, "sessions": finished_sessions,
                  "disk_tier": disk_tier,
                  "session_slo": session_slo_counts(finished_sessions, baseline_count, args.session_slo_seconds),
                  "session_latency": {
                      "count": len(finished_sessions), "percentile_method": "nearest rank",
                      **{metric: percentiles([row[metric] for row in finished_sessions])
                         for metric in ("end_to_end_seconds", "vm_launch_to_completion_seconds")}},
                  "incoming_tools": summarize(incoming, args.tool_slo_seconds),
                  "baseline_tools_finishing_after_arrival": summarize(baseline_after, args.tool_slo_seconds),
                  "arrival_to_first_tool_completion_seconds": (
                      min(row["finished_at"] for row in incoming) - arrival if incoming else None),
                  "arrival_to_replay_completion_seconds": (
                      finished_sessions[-1]["replay_finished_at"] - arrival if arrival is not None else None)}
        (path / "tool-timings.jsonl").write_text("".join(json.dumps(row) + "\n" for row in tools))
        (path / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
    finally:
        try:
            for vm in reversed(vms):
                vm.stop()
        finally:
            try:
                try:
                    if wake_gate is not None:
                        wake_gate.close()
                finally:
                    if gate is not None:
                        gate.close()
            finally:
                network.close()


def run_unloaded_control(args, ids, cpu_count):
    print(f"Starting unloaded node 0 control ({len(ids)} serial VMs)", flush=True)
    ids_file = args.output / "instance-ids.txt"
    ids_file.write_text("\n".join(ids) + "\n")
    output = args.output / "unloaded"
    command = [sys.executable, str(Path(scale.__file__).resolve()), "--run",
               "--output", str(output), "--instance-ids-file", str(ids_file),
               "--serial-sessions", str(len(ids)), "--seed", str(args.seed),
               "--cpu-node", "0", "--numa-node", "0", "--guest-vcpus", str(cpu_count),
               "--guest-memory-ceiling-mib", str(args.guest_memory_mib),
               "--memory-threshold-percent", str(args.memory_threshold_percent),
               "--inference-endpoint", args.inference_endpoint, "--replay-inference-latency",
               "--max-turns", str(args.max_turns), "--network-subnet", args.network_subnet,
               "--idle-every", str(args.idle_every), "--idle-seconds", str(args.idle_seconds),
               "--sample-interval-seconds", str(args.cpu_sample_interval_seconds)]
    if args.local_artifact_cache:
        command += ["--local-artifact-cache", str(args.local_artifact_cache)]
    env = os.environ.copy()
    env.pop("MICROVM_CPUSET", None)
    proc = subprocess.Popen(command, env=env)
    try:
        if proc.wait():
            raise subprocess.CalledProcessError(proc.returncode, command)
    except KeyboardInterrupt:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            proc.wait()
        raise
    summary_path = output / "session-timing-summary.json"
    summary = json.loads(summary_path.read_text())
    if summary["completed_sessions"] != len(ids):
        raise RuntimeError(f"incomplete unloaded control; see {summary_path}")
    return summary_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-only", action="store_true", help="run the 18 fast-tier sessions only")
    parser.add_argument("--disk-tier-smoke", action="store_true",
                        help="checkpoint one idle YIG sandbox and restore it on node 1")
    parser.add_argument("--disk-tier", action="store_true", help="run the full three-tier comparison")
    parser.add_argument("--full-comparison", action="store_true",
                        help="run three disk-tier mechanisms, demotion without promotion, and a serial unloaded control")
    parser.add_argument("--resident-impact", action="store_true",
                        help="run zero-arrival resident controls and compare with the saved three-arrival runs")
    parser.add_argument("--logical-memory-percent", type=float,
                        help="run fresh resident-impact cases with this percentage of each node's RAM for VM admission")
    parser.add_argument("--residents-per-node", type=int,
                        help="maximum resident VMs per tier in the logical memory model")
    parser.add_argument("--all-promotion-variants", action="store_true",
                        help="run each logical-memory placement case with promotion on and off")
    parser.add_argument("--mixed-placement", action="store_true",
                        help="add a promotion-on run with one incoming session per placement policy")
    parser.add_argument("--reference-run", type=Path,
                        help="reuse the trace cohort and report differences from a previous full comparison")
    parser.add_argument("--case", choices=tuple(CASES),
                        help="run one disk-tier mechanism instead of all three")
    parser.add_argument("--tier-arrival-schedule", type=Path,
                        help="optional microvm-admission-schedule-v1 JSON; defaults to a seeded arrival model")
    parser.add_argument("--arrival-mean-gap-seconds", type=float, default=AZURE_SAMPLE_MEAN_GAP_SECONDS,
                        help="synthetic mean gap before compression (default: about 2.01 seconds)")
    parser.add_argument("--arrival-log-scale", type=float, default=1,
                        help="time scaling for compressed arrival gaps: seconds × log1p(gap in seconds)")
    parser.add_argument("--incoming-sessions", type=int, default=3)
    parser.add_argument("--fast-tier-sessions", type=int, default=18)
    parser.add_argument("--min-baseline-phases", type=int, default=2,
                        help="wait for this many distinct observed execution phases before extra arrivals")
    parser.add_argument("--admission-headroom-gib", type=float, default=6,
                        help="reserve this much RAM when admitting a new VM")
    parser.add_argument("--tier-admission-budget-gib", type=float, nargs=2, metavar=("NODE0", "NODE1"),
                        help="cap each tier's admitted RAM after warm-up while retaining the physical guard")
    parser.add_argument("--restore-min-residence-seconds", type=float, default=10,
                        help="minimum seconds before a restored or migrated VM is eligible for another move")
    parser.add_argument("--promotion-interval-seconds", type=float, default=1,
                        help="interval between node 1 to node 0 promotion checks; 0 disables promotion")
    parser.add_argument("--promotion-policy", choices=("headroom", "slo"), default="headroom",
                        help="promote based on free RAM or on per-turn session SLO forecasts")
    parser.add_argument("--allow-unsaturated", action="store_true",
                        help="allow dry-load comparisons where the baseline leaves room on either tier")
    parser.add_argument("--checkpoint-dir", type=Path, help="disk directory for the full disk tier")
    parser.add_argument("--local-artifact-cache", type=Path,
                        help="cache workspace images on the client before launching any VM")
    parser.add_argument("--disk-tier-instance", default="django__django-10914",
                        help="YIG catalog instance to use for the disk tier smoke test")
    parser.add_argument("--baseline-sessions", type=int, default=None)
    parser.add_argument("--baseline-launch-gap-seconds", type=float, default=1.0,
                        help="spacing between baseline VM launches; 0 launches back-to-back")
    parser.add_argument("--seed", type=int, default=20261001)
    parser.add_argument("--inference-endpoint", default=os.environ.get(
        "MICROVM_INFERENCE_ENDPOINT", "http://130.127.133.55:8080/v1/inference"))
    parser.add_argument("--network-subnet", help="private IPv4 subnet; defaults to an unused /24")
    parser.add_argument("--guest-memory-mib", type=int)
    parser.add_argument("--max-turns", type=int, default=1000)
    parser.add_argument("--boot-timeout", type=float, default=900)
    parser.add_argument("--replay-timeout", type=float, default=14400)
    parser.add_argument("--arrival-delay", type=float, default=5,
                        help="seconds from baseline replay release to the incoming request")
    parser.add_argument("--idle-every", type=int, default=5, help="turns between synthetic user waits")
    parser.add_argument("--idle-seconds", type=float, default=10)
    parser.add_argument("--memory-threshold-percent", type=float, default=90)
    parser.add_argument("--tool-slo-seconds", type=float, help="optional deadline for an individual tool")
    parser.add_argument("--session-slo-seconds", type=float, default=95.55,
                        help="session SLO deadline (default: 95.55 seconds)")
    parser.add_argument("--session-slo-metric", choices=("active_replay_seconds", "end_to_end_seconds"),
                        help="disk-tier SLO clock; defaults to tool and inference time")
    parser.add_argument("--cpu-sample-interval-seconds", type=float, default=0.25,
                        help="interval for sampling CPU utilization across each host NUMA node")
    args = parser.parse_args()
    scaled = args.logical_memory_percent is not None
    if scaled or args.residents_per_node is not None:
        if (not args.resident_impact or not scaled or args.residents_per_node is None
                or not 0 < args.logical_memory_percent <= 100
                or not 1 <= args.residents_per_node <= 124):
            parser.error("the logical model requires --resident-impact, a positive RAM percentage, and resident slots per node")
    if args.all_promotion_variants and not scaled:
        parser.error("--all-promotion-variants requires the logical memory model")
    if args.mixed_placement and not scaled:
        parser.error("--mixed-placement requires the logical memory model")
    previous_plan = None
    if args.resident_impact:
        if not args.reference_run or args.full_comparison or args.case or args.baseline_only or args.disk_tier_smoke:
            parser.error("--resident-impact requires --reference-run and runs both zero-arrival controls")
        try:
            import matplotlib
        except ImportError as exc:
            parser.error(f"--resident-impact requires Matplotlib ({exc})")
        previous_plan = json.loads((args.reference_run / "plan.json").read_text())
        if not previous_plan["disk_tier"] or previous_plan["incoming_sessions"] != 3:
            parser.error("resident impact requires a saved disk-tier run with three added sessions")
        for name in ("baseline_sessions", "fast_tier_sessions", "incoming_sessions",
                     "min_baseline_phases", "admission_headroom_gib", "tier_admission_budget_gib",
                     "arrival_mean_gap_seconds", "arrival_log_scale",
                     "restore_min_residence_seconds", "promotion_interval_seconds", "promotion_policy",
                     "allow_unsaturated", "seed", "inference_endpoint", "guest_memory_mib",
                     "max_turns", "boot_timeout", "replay_timeout", "idle_every", "idle_seconds",
                     "memory_threshold_percent", "tool_slo_seconds", "session_slo_seconds",
                     "session_slo_metric", "cpu_sample_interval_seconds"):
            setattr(args, name, previous_plan[name])
        for name in ("local_artifact_cache", "checkpoint_dir"):
            value = previous_plan.get(name)
            setattr(args, name, Path(value) if value else None)
        if args.promotion_interval_seconds <= 0 or args.allow_unsaturated:
            parser.error("reference must have promotion enabled for the main mechanisms and enforce capacity")
        args.disk_tier = True
    if args.full_comparison:
        args.disk_tier = True
        if args.case or args.allow_unsaturated or args.promotion_interval_seconds <= 0 or args.incoming_sessions != 3:
            parser.error("--full-comparison requires both tiers at capacity, promotion on, and three incoming sessions")
        try:
            from plot_incoming_cdf import plot_incoming
        except ImportError as exc:
            parser.error(f"--full-comparison requires Matplotlib ({exc})")
    elif args.reference_run and not args.resident_impact:
        parser.error("--reference-run requires --full-comparison or --resident-impact")
    if args.case is not None and not args.disk_tier:
        parser.error("--case requires --disk-tier")
    if args.session_slo_metric is not None and not args.disk_tier:
        parser.error("--session-slo-metric requires --disk-tier")
    if args.disk_tier and args.session_slo_metric is None:
        args.session_slo_metric = "active_replay_seconds"
    if args.baseline_sessions is None:
        args.baseline_sessions = 38 if args.disk_tier else 18
    if args.tier_admission_budget_gib is not None:
        if not args.disk_tier or any(not math.isfinite(value) or value <= 0
                                    for value in args.tier_admission_budget_gib):
            parser.error("--tier-admission-budget-gib requires --disk-tier and two positive limits")
    if args.disk_tier:
        if args.disk_tier_smoke or args.baseline_only:
            parser.error("--disk-tier is a separate comparison mode")
        count = args.baseline_sessions + args.incoming_sessions
        if (not 1 <= args.fast_tier_sessions < args.baseline_sessions
                or args.incoming_sessions < 1 or count > 252 or args.idle_every < 1
                or not 1 <= args.min_baseline_phases <= min(3, args.baseline_sessions)
                or not math.isfinite(args.promotion_interval_seconds) or args.promotion_interval_seconds < 0
                or any(not math.isfinite(value) or value <= 0 for value in
                       (args.arrival_log_scale, args.arrival_mean_gap_seconds, args.admission_headroom_gib,
                        args.restore_min_residence_seconds))):
            parser.error("invalid three-tier cohort, arrival scale, idle turns, or memory headroom")
        if args.resident_impact:
            args.tier_launch_offsets = previous_plan["tier_launch_offsets"][:args.baseline_sessions]
            args.tier_arrival_model = previous_plan["tier_arrival_model"]
            if len(args.tier_launch_offsets) != args.baseline_sessions:
                parser.error("reference is missing resident launch offsets")
        else:
            args.tier_launch_offsets, args.tier_arrival_model = tier_arrival_plan(args, count)
        args.guest_memory_mib = args.guest_memory_mib or 16 * 1024
    elif args.tier_arrival_schedule is not None:
        parser.error("--tier-arrival-schedule requires --disk-tier")
    if args.promotion_policy == "slo" and not args.disk_tier:
        parser.error("--promotion-policy slo requires --disk-tier")
    if args.disk_tier_smoke:
        if args.baseline_only:
            parser.error("--disk-tier-smoke and --baseline-only are separate modes")
        args.baseline_only = True
        args.baseline_sessions = 1
        args.idle_every = 1
        args.guest_memory_mib = args.guest_memory_mib or 16 * 1024
    if (not 1 <= args.baseline_sessions <= 252 or args.max_turns < 1 or args.idle_every < 0
            or not math.isfinite(args.baseline_launch_gap_seconds) or args.baseline_launch_gap_seconds < 0
            or not 0 < args.memory_threshold_percent < 100
            or (args.guest_memory_mib is not None and args.guest_memory_mib < 1)
            or any(not math.isfinite(value) or value <= 0 for value in
                   (args.boot_timeout, args.replay_timeout, args.arrival_delay, args.idle_seconds,
                    args.cpu_sample_interval_seconds, args.session_slo_seconds))
            or (args.tool_slo_seconds is not None
                and (not math.isfinite(args.tool_slo_seconds) or args.tool_slo_seconds <= 0))):
        parser.error("invalid session count, memory limit, or timing arguments")
    if os.geteuid() != 0 or scale.swap_bytes():
        parser.error("run as root with host swap disabled")
    required = ("cloud-hypervisor", "taskset", "ip", "iptables")
    if args.disk_tier_smoke or args.disk_tier:
        required += ("curl", "findmnt")
    if any(shutil.which(tool) is None for tool in required) or not Path("/dev/kvm").exists():
        parser.error("requires Cloud Hypervisor, taskset, ip, iptables and /dev/kvm")
    scale.validate_inference_endpoint(args.inference_endpoint)
    try:
        args.network_subnet = select_guest_subnet(args.network_subnet)
    except ValueError as exc:
        parser.error(str(exc))
    policies = policy_plan()
    if any(limits(policy) != (policy["target"], policy["target"]) for policy in policies):
        parser.error("expected fixed CPUFreq limits of 2.0 GHz on node 0 and 1.4 GHz on node 1")
    available = os.sched_getaffinity(0)
    node_cpus = {node: scale.parse_cpu_list(
        Path(f"/sys/devices/system/node/node{node}/cpulist").read_text()) for node in (0, 1)}
    cpus = {node: sorted(available.intersection(cpus)) for node, cpus in node_cpus.items()}
    if not all(cpus.values()):
        parser.error("process must have CPUs available on both nodes")
    count = args.baseline_sessions + (args.incoming_sessions if args.disk_tier else int(not args.baseline_only))
    previous_results = None
    if args.reference_run:
        if previous_plan is None:
            previous_plan = json.loads((args.reference_run / "plan.json").read_text())
        ids = previous_plan["instance_ids"]
        if (len(ids) != count or len(set(ids)) != count
                or previous_plan["baseline_sessions"] != args.baseline_sessions):
            parser.error(f"reference must have {args.baseline_sessions} baseline and three incoming traces")
        if not scaled:
            previous_results = json.loads((args.reference_run / "comparison-with-control.json").read_text())
            expected = {"remote-compute", "demote", "local-compute", "demote-no-promotion"}
            if (len(previous_results) != len(expected)
                    or {result["case"] for result in previous_results} != expected
                    or any([row["instance_id"] for row in result["sessions"]] != ids
                           for result in previous_results)):
                parser.error("reference must have completed all four cases with the same trace cohort")
        if args.resident_impact:
            if any(cpus[node] != previous_plan["host_cpus"][str(node)] for node in cpus):
                parser.error("available CPUs differ from the reference run")
            if scaled:
                slots = args.residents_per_node
                previous_fast = args.fast_tier_sessions
                previous_baseline = args.baseline_sessions
                if slots > min(previous_fast, previous_baseline - previous_fast):
                    parser.error("reference lacks enough residents on each tier for the logical model")
                ids = ids[:slots] + ids[previous_fast:previous_fast + slots] + ids[previous_baseline:]
                args.fast_tier_sessions = slots
                args.baseline_sessions = 2 * slots
                offsets = previous_plan["tier_launch_offsets"]
                args.tier_launch_offsets = offsets[:2 * slots]
                args.tier_launch_offsets += [args.tier_launch_offsets[-1] + offset - offsets[previous_baseline - 1]
                                             for offset in offsets[previous_baseline:]]
                args.tier_admission_budget_gib = None
            else:
                ids = ids[:args.baseline_sessions]
                args.incoming_sessions = 0
            count = len(ids)
    else:
        ids = sorted(scale.load_instance_ids(args.inference_endpoint, None, None, []))
        if args.disk_tier_smoke:
            if args.disk_tier_instance not in ids:
                parser.error("disk tier instance is not in the remote YIG catalog")
            ids = [args.disk_tier_instance]
        random.Random(args.seed).shuffle(ids)
        if len(ids) < count:
            parser.error(f"need {count} distinct YIG instances")
        ids = ids[:count]
    args.local_artifacts = (scale.cache_workspace_artifacts(args.local_artifact_cache,
                                                           args.inference_endpoint, ids)
                            if args.local_artifact_cache else {})
    if args.disk_tier and args.promotion_policy == "slo":
        print(f"Reading recorded turn counts and inference delays for {count} YIG traces", flush=True)
        args.slo_profiles = trace_profiles(args.inference_endpoint, ids, args.max_turns)
    args.guest_memory_mib = args.guest_memory_mib or scale.numa_node_memory_bytes(0)[0] // 2**20
    assets = scale.ROOT / "microvm-assets"
    kernel = Path(os.environ.get("MICROVM_KERNEL", assets / "vmlinuz"))
    initramfs = scale.ensure_guest_initramfs(kernel)
    args.output.mkdir(parents=True)
    if args.resident_impact:
        rootfs = (args.reference_run / "replay-rootfs.img").resolve()
        if not rootfs.is_file():
            parser.error("resident impact requires the original replay-rootfs.img in the reference run")
    else:
        rootfs = (args.output / "replay-rootfs.img").resolve()
        scale.prepare_guest(assets / "rootfs-tree", rootfs)
    plan = {**vars(args), "output": str(args.output), "instance_ids": ids, "host_cpus": cpus,
            "cpu_sampling_node_cpus": node_cpus,
            "recorded_inference_delays": True, "user_waits": "synthetic",
            "demoted_vm_compute_node": 0}
    (args.output / "plan.json").write_text(json.dumps(plan, indent=2, default=str) + "\n")
    controls = Path("/sys/fs/cgroup/cgroup.subtree_control")
    enable_cpuset = "cpuset" not in controls.read_text().split()

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"received signal {signum}")

    for signum in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(signum, interrupted)
    if enable_cpuset:
        controls.write_text("+cpuset")
    try:
        cases = (args.case,) if args.case else ("baseline",) if args.baseline_only else tuple(CASES)
        if args.full_comparison:
            cases += ("demote-no-promotion",)
        elif args.resident_impact:
            cases = ("resident-control-on", "resident-control-off")
            if scaled:
                if args.all_promotion_variants:
                    cases += tuple(variant for case in CASES for variant in (case, f"{case}-no-promotion"))
                else:
                    cases += (*CASES, "demote-no-promotion")
                if args.mixed_placement:
                    cases += ("mixed-placement",)
        results = []
        resident_controls = {}
        for case in cases:
            print(f"Starting {case}", flush=True)
            case_dir = args.output / case
            case_dir.mkdir()
            with sample_node_cpu(case_dir / CPU_SAMPLES, node_cpus, args.cpu_sample_interval_seconds):
                runner = run_tiered_case if args.disk_tier else run_case
                case_args = argparse.Namespace(**vars(args))
                case_ids = ids
                if case.endswith("-no-promotion") or case == "resident-control-off":
                    case_args.promotion_interval_seconds = 0
                if case in ("resident-control-on", "resident-control-off"):
                    case_args.incoming_sessions = 0
                    case_ids = ids[:args.baseline_sessions]
                result = runner(case_dir, case, case_ids, case_args, cpus, rootfs, kernel, initramfs)
            if case in ("resident-control-on", "resident-control-off"):
                resident_controls[case] = result
                (args.output / "resident-controls.json").write_text(json.dumps(resident_controls, indent=2) + "\n")
                if scaled:
                    continue
            results.append(result)
            comparison = ("comparison-with-control.json"
                          if case == "demote-no-promotion" and not (args.all_promotion_variants or args.mixed_placement)
                          else "comparison.json")
            (args.output / comparison).write_text(json.dumps(results, indent=2) + "\n")
            slo = result["session_slo"]
            label = {"active_replay_seconds": "tool + inference",
                     "end_to_end_seconds": "arrival-to-completion",
                     "vm_launch_to_completion_seconds": "launch-to-completion"}[slo["metric"]]
            print(f"{case}: {slo['sessions_met']}/{slo['sessions_tested']} sessions met "
                  f"the {slo['deadline_seconds']:.2f}s "
                  f"{label} SLO "
                  f"({slo['incoming_sessions_met']} incoming)", flush=True)
            if slo.get("sessions_unmeasured"):
                print(f"{case}: {slo['sessions_unmeasured']} sessions had incomplete SLO telemetry", flush=True)
    finally:
        if enable_cpuset:
            controls.write_text("-cpuset")

    if args.resident_impact:
        from plot_resident_impact import plot_resident_impact

        if scaled:
            for output in plot_case_slo_cdfs(args.output):
                print(f"Session SLO chart: {output}", flush=True)
        chart = plot_resident_impact(args.output, args.reference_run,
                                     resident_controls, results if scaled else previous_results,
                                     args.baseline_sessions, treatment_run=args.output if scaled else args.reference_run)
        print(f"Resident impact chart: {chart}", flush=True)
    elif args.full_comparison:
        unloaded = run_unloaded_control(args, ids, len(cpus[0]))
        for metric in METRICS:
            if metric == "active_replay_seconds" and any(metric not in result["session_latency"] for result in results):
                print("Active replay CDF requires complete tool and inference telemetry.", flush=True)
                continue
            chart = plot_comparison(args.output, metric, include_control=True,
                                    previous_results=previous_results,
                                    unloaded_summary=unloaded if metric == "vm_launch_to_completion_seconds" else None)
            print(f"Session latency chart: {chart}", flush=True)
        if all(row["active_replay_seconds"] is not None for result in results
               for row in result["sessions"][args.baseline_sessions:]):
            print(f"Incoming session latency chart: {plot_incoming(args.output)}", flush=True)
        else:
            print("Incoming session CDF requires complete newcomer tool and inference telemetry.", flush=True)
    elif len(cases) == len(CASES):
        try:
            print(f"Session latency chart: {plot_comparison(args.output)}", flush=True)
            print(f"VM launch latency chart: "
                  f"{plot_comparison(args.output, 'vm_launch_to_completion_seconds')}", flush=True)
            if args.disk_tier and all("active_replay_seconds" in result["session_latency"] for result in results):
                print(f"Active replay chart: {plot_comparison(args.output, 'active_replay_seconds')}", flush=True)
        except ImportError as exc:
            print(f"Session latency chart requires Matplotlib ({exc}). "
                  "Timing data is available in comparison.json.", flush=True)


if __name__ == "__main__":
    main()
