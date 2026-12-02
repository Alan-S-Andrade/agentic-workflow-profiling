#!/usr/bin/env python3
"""Export workload session finish percentiles from recorded LLM and tool CPU times.

Only sessions marked completed in the CPU profile are included. The delayed
scenario adds a seeded uniform 3–5 minute pause between consecutive recorded
steps, with no pause after the final step. Percentiles use the nearest rank.
"""

import argparse
import csv
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path


PERCENTILES = (50, 90, 95, 99)


def jsonl(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def seconds(value, label):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"invalid duration for {label}: {value!r}")
    return float(value)


def percentile(values, rank):
    ordered = sorted(values)
    return ordered[math.ceil(rank * len(ordered) / 100) - 1]


def session_delay(session, gaps, seed, minimum, maximum):
    digest = hashlib.sha256(f"{seed}\0{session}".encode()).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    return math.fsum(rng.uniform(minimum, maximum) for _ in range(gaps))


def collect(trace_catalog, profile, seed, minimum, maximum):
    inventory = {row["session"]: row for row in json.loads(
        (trace_catalog / "inventory.json").read_text())}
    coverage = json.loads((profile / "coverage.json").read_text())
    if len(coverage) != len({row["session"] for row in coverage}):
        raise ValueError("duplicate sessions in CPU profile coverage")
    completed = {row["session"]: row for row in coverage if row["status"] == "completed"}
    if not completed:
        raise ValueError("CPU profile has no completed sessions")

    cpu_steps = defaultdict(dict)
    for row in jsonl(profile / "steps.jsonl"):
        session, step = row["session"], row["step"]
        if session not in completed or step in cpu_steps[session]:
            raise ValueError(f"unexpected or duplicate CPU step: {session}, {step}")
        cpu_steps[session][step] = row
    if set(cpu_steps) != set(completed):
        raise ValueError("completed sessions and CPU step rows do not match")

    by_workload = defaultdict(lambda: {"active_only": [], "with_user_delay": [], "gaps": 0})
    for session, coverage_row in completed.items():
        if session not in inventory:
            raise ValueError(f"missing inference manifest for {session}")
        inventory_row = inventory[session]
        manifest = json.loads((trace_catalog / inventory_row["manifest"]).read_text())
        workload = inventory_row["workload"]
        if (manifest["session"] != session or manifest["trace_id"] is None
                or coverage_row["workload"] != workload):
            raise ValueError(f"manifest or coverage mismatch for {session}")

        events = manifest["events"]
        steps = {event["step"] for event in events}
        if set(cpu_steps[session]) != steps:
            raise ValueError(f"incomplete CPU step coverage for {session}")
        tool_counts = Counter(event["step"] for event in events if event["kind"] == "tool")
        tool_times = []
        for step, row in cpu_steps[session].items():
            if (row["trace_id"] != manifest["trace_id"] or row["workload"] != workload
                    or row["tool_calls"] != tool_counts[step]):
                raise ValueError(f"CPU step does not match {session}, step {step}")
            tool_times.append(seconds(row["tool_cpu_seconds"], f"{session}, step {step} tool CPU"))
        llm_times = [seconds(event["seconds"], f"{session} inference")
                     for event in events if event["kind"] == "inference"]
        active = math.fsum(llm_times) + math.fsum(tool_times)
        gaps = max(len(steps) - 1, 0)
        delayed = active + session_delay(session, gaps, seed, minimum, maximum)
        group = by_workload[workload]
        group["active_only"].append(active)
        group["with_user_delay"].append(delayed)
        group["gaps"] += gaps
    return by_workload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-catalog", type=Path, default=Path("traces/results-inference-catalog"))
    parser.add_argument("--cpu-profile", type=Path, default=Path("traces/results-tool-cpu-272"))
    parser.add_argument("--output", type=Path,
                        default=Path("traces/results-tool-cpu-272/session-finish-percentiles.csv"))
    parser.add_argument("--delay-min-seconds", type=float, default=180)
    parser.add_argument("--delay-max-seconds", type=float, default=300)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if (not math.isfinite(args.delay_min_seconds) or not math.isfinite(args.delay_max_seconds)
            or args.delay_min_seconds < 0 or args.delay_max_seconds < args.delay_min_seconds):
        parser.error("delay bounds must be finite, nonnegative, and ordered")

    try:
        values = collect(args.trace_catalog, args.cpu_profile, args.seed,
                         args.delay_min_seconds, args.delay_max_seconds)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", newline="") as stream:
            fields = ["workload", "scenario", "sessions", "injected_delay_gaps",
                      *(f"p{rank}_finish_seconds" for rank in PERCENTILES)]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for workload in sorted(values):
                group = values[workload]
                for scenario in ("active_only", "with_user_delay"):
                    durations = group[scenario]
                    writer.writerow({
                        "workload": workload, "scenario": scenario,
                        "sessions": len(durations),
                        "injected_delay_gaps": group["gaps"] if scenario == "with_user_delay" else 0,
                        **{f"p{rank}_finish_seconds": f"{percentile(durations, rank):.6f}"
                           for rank in PERCENTILES},
                    })
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(args.output)


if __name__ == "__main__":
    main()
