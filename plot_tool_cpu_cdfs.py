#!/usr/bin/env python3
"""Plot empirical CDFs of CPU time for tool calls or external shell commands."""

import argparse
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import PercentFormatter


def read_samples(path):
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    times_ms = sorted(1000 * row["cpu_seconds"] for row in rows)
    if not times_ms or any(not math.isfinite(time) or time < 0 for time in times_ms):
        raise ValueError(f"expected finite, nonnegative CPU times in {path}")
    return times_ms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yig", type=Path, required=True)
    parser.add_argument("--dabstep", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--shell-commands", action="store_true",
                        help="label inputs as individual external command timings")
    args = parser.parse_args()

    workloads = [("SWE-bench (YIG)", "yig", read_samples(args.yig)),
                 ("DABStep", "dabstep", read_samples(args.dabstep))]
    smallest = min(times[0] for _, _, times in workloads)
    largest = max(times[-1] for _, _, times in workloads)
    left = smallest / 1.2 if smallest > 0 else 0
    right = max(largest * 1.2, 1e-9)
    args.output.mkdir(parents=True, exist_ok=True)
    unit = "external command" if args.shell_commands else "tool call"
    filename = "shell-command-cpu-cdf" if args.shell_commands else "tool-cpu-cdf"

    for title, name, times in workloads:
        count = len(times)
        fig, ax = plt.subplots(figsize=(5.4, 3.5), layout="constrained")
        ax.step([left, *times, right], [0, *(i / count for i in range(1, count + 1)), 1],
                where="post", color="black")
        if smallest > 0:
            ax.set_xscale("log")
        ax.set(title=f"{title} • {count} {unit}s",
               xlabel=f"CPU time per {unit} (ms)", ylabel=f"Fraction of {unit}s",
               xlim=(left, right), ylim=(0, 1.02))
        ax.yaxis.set_major_formatter(PercentFormatter(1))
        ax.grid(alpha=0.25)
        output = args.output / f"{name}-{filename}.png"
        fig.savefig(output, dpi=180)
        plt.close(fig)
        print(output)


if __name__ == "__main__":
    main()
