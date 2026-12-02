#!/usr/bin/env python3
"""Measure peak resident VM memory for one full replay per workload."""
import argparse
import json
import os
import random
import subprocess
from pathlib import Path

from results_microvm_experiment import prepared_sessions, read_json, runner_command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, action="append", required=True,
                        help="builder output directory, repeatable")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, help="set for reproducible session selection")
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--timeout", type=float, default=3600, help="per-VM timeout in seconds")
    parser.add_argument("--inference-endpoint", default=os.environ.get("RESULTS_INFERENCE_ENDPOINT"))
    args = parser.parse_args()
    if min(args.cpus, args.memory_mib, args.timeout) <= 0:
        parser.error("CPU count, memory and timeout must be positive")
    try:
        workloads = prepared_sessions(args.catalog)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"could not load prepared disk catalog: {exc}")
    if not workloads:
        parser.error("no built disks found in the catalogs")
    if not args.inference_endpoint:
        parser.error("set --inference-endpoint or RESULTS_INFERENCE_ENDPOINT to the results server")
    args.output.mkdir(parents=True)
    seed = args.seed if args.seed is not None else random.SystemRandom().getrandbits(64)
    rng = random.Random(seed)
    report = {"seed": seed, "cpus": args.cpus, "memory_mib": args.memory_mib, "workloads": {}}
    for workload, sessions in sorted(workloads.items()):
        session, disk = rng.choice(sorted(sessions.items()))
        target = args.output / workload
        row = {"session": session, "candidates": len(sessions)}
        result = subprocess.run(runner_command(
            args, disk, target, ["--timeout", str(args.timeout)],
        ))
        if result.returncode:
            row["status"] = "failed"
        else:
            row.update(status="completed", peak_bytes=read_json(target / "memory.json")["peak_bytes"],
                       end_to_end_seconds=read_json(target / "summary.json")["end_to_end_seconds"])
            print(f"{workload}: {row['peak_bytes'] / 2**20:.1f} MiB peak PSS", flush=True)
        report["workloads"][workload] = row
        (args.output / "profiles.json").write_text(json.dumps(report, indent=2) + "\n")
    if any(row["status"] != "completed" for row in report["workloads"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
