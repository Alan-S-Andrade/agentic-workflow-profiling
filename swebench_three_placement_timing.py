#!/usr/bin/env python3
"""Compare serial SWE-bench replay time across three NUMA placements.

The same remotely served YIG instances are replayed in the same seeded order
for each case. One microVM runs at a time; the reported means are per-session
VM-launch-to-last-turn durations, not total experiment wall time.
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


CASES = (
    ("local-cpu-local-memory", 0, 0),
    ("local-cpu-remote-memory", 0, 1),
    ("remote-cpu-remote-memory", 1, 1),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="new directory for all three cases and the comparison")
    parser.add_argument("--sessions", type=int, default=10,
                        help="serial sessions per case (default: 10)")
    parser.add_argument("--inference-endpoint", default=os.environ.get(
        "MICROVM_INFERENCE_ENDPOINT", "http://130.127.133.55:8080/v1/inference"))
    parser.add_argument("--instance-catalog-url",
                        help="override the remote /v1/instances catalog URL")
    parser.add_argument("--instance-ids-file", type=Path,
                        help="optional local list of remote instance IDs")
    parser.add_argument("--seed", type=int, default=20261001)
    parser.add_argument("--guest-vcpus", type=int, default=0,
                        help="vCPUs per VM; 0 uses the selected node's full CPU set")
    parser.add_argument("--local-core-frequency-mhz", type=int, default=2000)
    parser.add_argument("--remote-core-frequency-mhz", type=int, default=1400)
    parser.add_argument("--replay-inference-latency", action="store_true",
                        help="replay recorded inference delays as well as tool calls")
    parser.add_argument("--allow-swap", action="store_true")
    args = parser.parse_args()

    if args.sessions < 1:
        parser.error("--sessions must be positive")
    if args.guest_vcpus < 0:
        parser.error("--guest-vcpus must be nonnegative")
    if args.local_core_frequency_mhz < 1 or args.remote_core_frequency_mhz < 1:
        parser.error("frequency limits must be positive")
    if os.geteuid() != 0:
        parser.error("run as root (for CPU frequency control and microVM networking)")
    scale.validate_inference_endpoint(args.inference_endpoint)
    instances = scale.load_instance_ids(args.inference_endpoint, args.instance_catalog_url,
                                        args.instance_ids_file, [])
    if not instances:
        parser.error("the remote trace catalog is empty")

    args.output.mkdir(parents=True, exist_ok=False)
    ids_file = args.output / "instance-ids.txt"
    ids_file.write_text("\n".join(instances) + "\n")
    child_env = os.environ.copy()
    child_env.pop("MICROVM_CPUSET", None)
    summary = {
        "inference_endpoint": args.inference_endpoint,
        "sessions_per_case": args.sessions,
        "seed": args.seed,
        "cpu_frequency_mhz": {"node0": args.local_core_frequency_mhz,
                              "node1": args.remote_core_frequency_mhz},
        "measurement": "VM launch through completion of the last replay turn; includes boot, artifact download, inference requests, and tool execution",
        "replay_phase_measurement": "first replay turn request through completion of the last replay turn; VM memory and CPU placement remain fixed throughout",
        "cases": [],
    }
    summary_path = args.output / "three-placement-summary.json"
    controller = scale.CpuFrequencyController(0, 1,
                                              args.local_core_frequency_mhz,
                                              args.remote_core_frequency_mhz)
    active: subprocess.Popen | None = None
    previous_handlers = {}

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"received signal {signum}")

    try:
        for signum in (signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, interrupted)
        summary["cpu_frequency_policies"] = controller.apply()
        summary_path.write_text(json.dumps(summary, indent=2) + "\n")

        reference_ids = None
        runner = Path(scale.__file__).resolve()
        for name, cpu_node, memory_node in CASES:
            case_dir = args.output / name
            command = [sys.executable, str(runner),
                       "--output", str(case_dir),
                       "--inference-endpoint", args.inference_endpoint,
                       "--instance-ids-file", str(ids_file),
                       "--seed", str(args.seed),
                       "--serial-sessions", str(args.sessions),
                       "--cpu-node", str(cpu_node),
                       "--numa-node", str(memory_node), "--run"]
            if args.guest_vcpus:
                command.extend(["--guest-vcpus", str(args.guest_vcpus)])
            if args.replay_inference_latency:
                command.append("--replay-inference-latency")
            if args.allow_swap:
                command.append("--allow-swap")

            print(f"Running {name}: CPU node {cpu_node}, memory node {memory_node}", flush=True)
            active = subprocess.Popen(command, env=child_env)
            returncode = active.wait()
            active = None
            if returncode:
                raise RuntimeError(f"{name} failed with exit code {returncode}; see {case_dir}")
            timing = json.loads((case_dir / "session-timing-summary.json").read_text())
            if timing["completed_sessions"] != args.sessions:
                raise RuntimeError(f"{name} completed {timing['completed_sessions']}/{args.sessions} sessions")
            instance_ids = [sample["instance_id"] for sample in timing["samples"]]
            if reference_ids is None:
                reference_ids = instance_ids
            elif instance_ids != reference_ids:
                raise RuntimeError(f"{name} used a different instance order")
            summary["cases"].append({"name": name, "cpu_node": cpu_node,
                                     "memory_node": memory_node,
                                     "mean_end_to_end_seconds": timing["mean_end_to_end_seconds"],
                                     "median_end_to_end_seconds": timing["median_end_to_end_seconds"],
                                     "mean_startup_seconds": timing["mean_startup_seconds"],
                                     "mean_replay_phase_seconds": timing["mean_replay_phase_seconds"],
                                     "samples": timing["samples"]})
            summary_path.write_text(json.dumps(summary, indent=2) + "\n")
            print(f"{name}: mean replay {timing['mean_replay_phase_seconds']:.2f} s; "
                  f"mean end-to-end {timing['mean_end_to_end_seconds']:.2f} s", flush=True)
    finally:
        if active is not None and active.poll() is None:
            active.send_signal(signal.SIGINT)
            try:
                active.wait(timeout=30)
            except subprocess.TimeoutExpired:
                active.terminate()
                active.wait(timeout=10)
        original_error = sys.exc_info()[1]
        try:
            controller.restore()
        except Exception as restore_error:
            if original_error is None:
                raise
            print(f"CPU frequency restoration also failed: {restore_error}", file=sys.stderr)
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)

    print(f"Comparison: {summary_path}")


if __name__ == "__main__":
    main()
