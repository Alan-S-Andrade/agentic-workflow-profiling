#!/usr/bin/env python3
"""Plot workload-wide Topdown L1 and L2 pies from the profiler's steps.jsonl.

Each measured step across all sessions in a workload contributes equally.
The L2 pie replaces Backend Bound with its Memory Bound and Core Bound parts.
"""

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt


L1_KEYS = ("retiring", "bad_speculation", "frontend_bound", "backend_bound")
L2_KEYS = ("retiring", "bad_speculation", "frontend_bound", "memory_bound", "core_bound")
L1_LABELS = ("Retiring", "Bad speculation", "Frontend bound", "Backend bound")
L2_LABELS = ("Retiring", "Bad speculation", "Frontend bound", "Memory bound", "Core bound")
L1_COLORS = ("#4c9f70", "#d97941", "#4277b5", "#8064a2")
L2_COLORS = ("#4c9f70", "#d97941", "#4277b5", "#aa91c8", "#675183")


def read_step_data(path):
    samples = defaultdict(list)
    sessions = defaultdict(set)
    workloads = set()
    with path.open() as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON on line {line_number} of {path}") from exc

            workload = row.get("workload")
            if not isinstance(workload, str):
                continue
            workloads.add(workload)
            if isinstance(row.get("session"), str):
                sessions[workload].add(row["session"])

            metrics = row.get("tma_percent")
            if not isinstance(metrics, dict):
                continue
            keys = set(L1_KEYS) | {"memory_bound", "core_bound"}
            values = {key: metrics.get(key) for key in keys}
            if any(type(value) not in (int, float) or not math.isfinite(value)
                   or value < 0 for value in values.values()):
                continue

            samples[workload].append(values)

    if not workloads:
        raise ValueError(f"no workload rows found in {path}; pass the profiler's steps.jsonl")
    return samples, sessions, workloads


def mean_metrics(rows):
    count = len(rows)
    return {key: sum(row[key] for row in rows) / count for key in rows[0]}


def draw_pie(axis, labels, values, colors, title):
    if sum(values) <= 0:
        axis.set_axis_off()
        axis.set_title(title, fontsize=11, pad=12)
        axis.text(0.5, 0.5, "No positive TMA values", ha="center", va="center")
        return
    axis.set_title(title, fontsize=11, pad=12)
    axis.pie(
        values,
        labels=labels,
        colors=colors,
        autopct="%1.1f%%",
        startangle=90,
        counterclock=False,
        textprops={"fontsize": 9},
        wedgeprops={"linewidth": 0.5, "edgecolor": "white"},
    )
    axis.set_aspect("equal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True,
                        help="steps.jsonl written by profile_results_tool_topdown.py")
    parser.add_argument("--output", type=Path, required=True, help="output PNG path")
    args = parser.parse_args()

    samples, sessions, workloads = read_step_data(args.input)
    workloads = sorted(workloads)
    fig, axes = plt.subplots(
        len(workloads), 2,
        figsize=(12, 4.5 * len(workloads)),
        squeeze=False,
        layout="constrained",
    )

    for row_index, workload in enumerate(workloads):
        means = mean_metrics(samples[workload]) if samples[workload] else None
        traces = len(sessions[workload])
        steps = len(samples[workload])
        suffix = f"{steps} measured steps across {traces} traces"
        l1_values = [means[key] for key in L1_KEYS] if means else [0.0] * len(L1_KEYS)
        l2_values = [means[key] for key in L2_KEYS] if means else [0.0] * len(L2_KEYS)
        draw_pie(
            axes[row_index, 0], L1_LABELS,
            l1_values, L1_COLORS,
            f"{workload} — Topdown L1\n{suffix}",
        )
        draw_pie(
            axes[row_index, 1], L2_LABELS,
            l2_values, L2_COLORS,
            f"{workload} — Topdown L2 (Backend split)\n{suffix}",
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output, dpi=180, bbox_inches="tight")
    plt.close(fig)
    print(args.output)


if __name__ == "__main__":
    main()
