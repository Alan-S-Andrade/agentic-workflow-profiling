#!/usr/bin/env python3
"""Find in-RAM SWE-bench sandbox capacity on node 0 versus the whole host.

Uses only instances advertised by the remote YIG trace server. Each guest
downloads its SWE-bench artifact into tmpfs and then waits without replaying
turns, so all admitted sandboxes remain resident at the same time. CPU threads
stay on node 0 in both cases. Host and per-VM swap must be disabled.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import swebench_microvm_scale_experiment as scale


CASES = (("node0-memory", 0), ("both-nodes-memory", None))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="new directory for both runs and the comparison")
    parser.add_argument("--max-sessions", type=int,
                        help="upper bound on simultaneously held sandboxes; defaults to all distinct catalog traces")
    parser.add_argument("--memory-threshold-percent", type=float, default=90.0,
                        help="stop before the selected RAM pool reaches this percentage (default: 90)")
    parser.add_argument("--inference-endpoint", default=os.environ.get(
        "MICROVM_INFERENCE_ENDPOINT", "http://130.127.133.55:8080/v1/inference"))
    parser.add_argument("--instance-catalog-url")
    parser.add_argument("--seed", type=int, default=20261001)
    parser.add_argument("--guest-vcpus", type=int, default=0,
                        help="vCPUs visible to each guest; 0 uses all node 0 CPUs")
    parser.add_argument("--guest-memory-ceiling-mib", type=int,
                        help="same guest-visible RAM ceiling in both cases; default is node 0's RAM size")
    parser.add_argument("--capacity-load-timeout-seconds", type=float, default=900.0)
    parser.add_argument("--capacity-settle-seconds", type=float, default=3.0)
    args = parser.parse_args()

    if args.max_sessions is not None and not 1 <= args.max_sessions <= 252:
        parser.error("--max-sessions must be between 1 and 252 for the default /24 VM subnet")
    if not 1 <= args.memory_threshold_percent < 100:
        parser.error("--memory-threshold-percent must be in [1, 100)")
    if args.guest_vcpus < 0 or args.capacity_load_timeout_seconds <= 0 or args.capacity_settle_seconds < 0:
        parser.error("vCPU count and capacity timing arguments must be nonnegative")
    if args.guest_memory_ceiling_mib is not None and args.guest_memory_ceiling_mib < 1:
        parser.error("--guest-memory-ceiling-mib must be positive")
    if os.geteuid() != 0:
        parser.error("run as root for microVM networking and cgroup setup")
    if scale.swap_bytes():
        parser.error("host swap is enabled; disable it before an in-RAM capacity run")
    scale.validate_inference_endpoint(args.inference_endpoint)
    instances = scale.load_instance_ids(args.inference_endpoint, args.instance_catalog_url, None, [])
    if not instances:
        parser.error("the remote YIG trace catalog is empty")
    max_sessions = args.max_sessions if args.max_sessions is not None else min(len(instances), 252)
    if max_sessions > len(instances):
        parser.error(f"requested {max_sessions} distinct sandboxes but the remote catalog has only {len(instances)} traces")
    guest_memory_ceiling_mib = (args.guest_memory_ceiling_mib or
                                scale.numa_node_memory_bytes(0)[0] // 1024**2)

    args.output.mkdir(parents=True, exist_ok=False)
    ids_file = args.output / "instance-ids.txt"
    ids_file.write_text("\n".join(instances) + "\n")
    summary_path = args.output / "memory-capacity-summary.json"
    summary = {"inference_endpoint": args.inference_endpoint,
               "remote_trace_count": len(instances), "seed": args.seed,
               "max_sessions_tested": max_sessions,
               "distinct_traces_only": True,
               "memory_threshold_percent": args.memory_threshold_percent,
               "host_swap_bytes": 0,
               "cpu_numa_node": 0,
               "guest_memory_ceiling_mib": guest_memory_ceiling_mib,
               "method": "admit one VM at a time; hold after its SWE-bench artifact is extracted into guest tmpfs; count simultaneous resident sandboxes below the selected RAM-pool threshold",
               "cases": []}
    active: subprocess.Popen | None = None
    previous_handlers = {}

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"received signal {signum}")

    try:
        for signum in (signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, interrupted)
        summary_path.write_text(json.dumps(summary, indent=2) + "\n")
        child_env = os.environ.copy()
        child_env.pop("MICROVM_CPUSET", None)
        runner = Path(scale.__file__).resolve()
        for name, memory_node in CASES:
            case_dir = args.output / name
            command = [sys.executable, str(runner),
                       "--output", str(case_dir),
                       "--inference-endpoint", args.inference_endpoint,
                       "--instance-ids-file", str(ids_file),
                       "--seed", str(args.seed),
                       "--stages", str(max_sessions),
                       "--capacity-hold", "--cpu-node", "0",
                       "--memory-threshold-percent", str(args.memory_threshold_percent),
                       "--capacity-load-timeout-seconds", str(args.capacity_load_timeout_seconds),
                       "--capacity-settle-seconds", str(args.capacity_settle_seconds),
                       "--guest-memory-ceiling-mib", str(guest_memory_ceiling_mib),
                       "--run"]
            if memory_node is not None:
                command.extend(["--numa-node", str(memory_node)])
            if args.guest_vcpus:
                command.extend(["--guest-vcpus", str(args.guest_vcpus)])
            print(f"Probing {name}: CPU node 0, "
                  f"memory {'node 0 only' if memory_node == 0 else 'system-wide RAM'}", flush=True)
            active = subprocess.Popen(command, env=child_env)
            returncode = active.wait()
            active = None
            if returncode:
                raise RuntimeError(f"{name} failed with exit code {returncode}; see {case_dir}")
            stage = case_dir / f"capacity-{max_sessions:03d}"
            result = json.loads((stage / "capacity-summary.json").read_text())
            summary["cases"].append({"name": name, **result})
            summary_path.write_text(json.dumps(summary, indent=2) + "\n")
            qualifier = "" if result["bounded_by_memory"] else "at least "
            print(f"{name}: {qualifier}{result['max_resident_sandboxes']} resident sandboxes "
                  f"({result['stop_reason']})", flush=True)
    finally:
        if active is not None and active.poll() is None:
            active.send_signal(signal.SIGINT)
            try:
                active.wait(timeout=60)
            except subprocess.TimeoutExpired:
                active.terminate()
                active.wait(timeout=10)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)

    print(f"Comparison: {summary_path}")


if __name__ == "__main__":
    main()
