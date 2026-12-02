#!/usr/bin/env python3
"""Plot four runtime CDFs for each workload in the prepared replay catalog."""
import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import PercentFormatter

from profile_results_tool_cpu import select_sessions


def read_json(path):
    return json.loads(path.read_text())


def jsonl(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def session_seconds(workload, source):
    if workload in {"DABstep", "mini-swe-agent"}:
        return next(row["elapsed_s"] for row in jsonl(source) if row.get("event") == "run_end")
    if workload == "harvey-labs":
        return read_json(source.with_name("metrics.json"))["wall_clock_seconds"]
    if workload == "tau2-bench":
        return read_json(source.with_name("result.json"))["duration"]
    if workload == "terminal-bench":
        execution = read_json(source.with_name("result.json"))["agent_execution"]
        start, end = (datetime.fromisoformat(execution[k].replace("Z", "+00:00"))
                      for k in ("started_at", "finished_at"))
        return (end - start).total_seconds()
    if workload == "EnterpriseOps-Gym":
        # This workload records elapsed event durations and has no session clock.
        return math.fsum(row["elapsed_seconds"] for row in jsonl(source))
    raise ValueError(f"unknown workload {workload}")


def collect(selected, trace_catalog, results_dir, profile):
    expected_sessions = {row["session"] for row, _ in selected}
    coverage = read_json(profile / "coverage.json")
    coverage_sessions = [row["session"] for row in coverage]
    if len(coverage_sessions) != len(set(coverage_sessions)) or set(coverage_sessions) != expected_sessions:
        raise ValueError("CPU coverage must list every selected prepared session exactly once")
    completed_sessions = {row["session"] for row in coverage if row["status"] == "completed"}
    if not completed_sessions:
        raise ValueError("CPU profile has no completed sessions")
    selected = [(row, disk) for row, disk in selected if row["session"] in completed_sessions]
    measurements = defaultdict(dict)
    for row in jsonl(profile / "steps.jsonl"):
        session, step = row["session"], row["step"]
        if session not in completed_sessions or step in measurements[session]:
            raise ValueError(f"unexpected or duplicate CPU sample for {session}, step {step}")
        measurements[session][step] = row

    distributions = defaultdict(lambda: [[], [], [], []])
    for row, _ in selected:
        workload, session = row["workload"], row["session"]
        manifest = read_json(trace_catalog / row["manifest"])
        events = manifest["events"]
        inference = dict.fromkeys((event["step"] for event in events), 0.0)
        tool_counts = Counter()
        for event in events:
            step = event["step"]
            if event["kind"] == "inference":
                inference[step] += event["seconds"]
            elif event["kind"] == "tool":
                tool_counts[step] += 1
        if measurements[session].keys() != inference.keys():
            raise ValueError(f"incomplete CPU step coverage for {session}")
        values = distributions[workload]
        values[0].append(session_seconds(workload, results_dir / session))
        for step, llm_seconds in inference.items():
            cpu = measurements[session][step]
            if (cpu["trace_id"] != manifest["trace_id"] or cpu["workload"] != workload
                    or cpu["tool_calls"] != tool_counts[step]):
                raise ValueError(f"CPU sample does not match {session}, step {step}")
            tool_seconds = cpu["tool_cpu_seconds"]
            values[1].append(tool_seconds)
            values[2].append(llm_seconds)
            values[3].append(llm_seconds + tool_seconds)
    return distributions


def plot(workload, series, output):
    if any(not times or any(not math.isfinite(t) or t < 0 for t in times) for times in series):
        raise ValueError(f"expected finite, nonnegative runtime samples for {workload}")
    session_label = ("Session event sum" if workload == "EnterpriseOps-Gym"
                     else "End-to-end session")
    labels = (session_label, "Tool CPU per step", "LLM inference per step", "LLM + tool CPU per step")
    fig, ax = plt.subplots(figsize=(7.5, 4.5), layout="constrained")
    right = max(max(times) for times in series) * 1.08 or 1
    for label, times in zip(labels, series):
        values = sorted(times)
        count = len(values)
        fractions = [i / count for i in range(count + 1)]
        ax.step([0, *values, right], [*fractions, 1], where="post", label=f"{label} (n={count:,})")
    ax.set_xscale("symlog", linthresh=.001)
    ax.set(title=workload, xlabel="Runtime (seconds)", ylabel="Cumulative fraction",
           xlim=(0, right), ylim=(0, 1.02))
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    ax.grid(alpha=.25)
    ax.legend()
    fig.savefig(output, dpi=180)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-catalog", type=Path, default=Path("traces/results-inference-catalog"))
    parser.add_argument("--disk-catalog", type=Path, action="append")
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--profile", type=Path, required=True, help="offline tool CPU profile output")
    parser.add_argument("--output", type=Path, required=True, help="new directory for the plots")
    args = parser.parse_args()
    disk_catalogs = args.disk_catalog or [Path("traces/results-replay-disks")]
    try:
        selected = select_sessions(args.trace_catalog, disk_catalogs)
        values = collect(selected, args.trace_catalog, args.results, args.profile)
        args.output.mkdir(parents=True)
        for workload, series in values.items():
            path = args.output / f"{workload}-runtime-cdf.png"
            plot(workload, series, path)
            print(path)
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
