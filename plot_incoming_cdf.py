#!/usr/bin/env python3
"""Plot the incoming sessions from a reactive placement comparison."""
import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def plot_incoming(run_dir):
    cases = json.loads((run_dir / "comparison-with-control.json").read_text())
    baseline = json.loads((run_dir / "plan.json").read_text())["baseline_sessions"]
    incoming = {case["case"]: [row for row in case["sessions"] if row["session"] > baseline]
                for case in cases}
    exact_startup = all(row.get("startup_plus_active_seconds") is not None
                        for rows in incoming.values() for row in rows)
    labels = {
        "remote-compute": "I. Node 1 CPUs",
        "demote": "II. Demote, promotion on",
        "local-compute": "III. Node 0 CPUs, remote RAM at launch",
        "demote-no-promotion": "IV. Demote, promotion off",
    }
    metrics = [
        ("Tool execution", lambda row: row["tool_seconds"]),
        ("Tools + inference", lambda row: row["active_replay_seconds"]),
        (("Cold startup + tools + inference" if exact_startup else "Startup + gate wait + active time"),
         lambda row: row["startup_plus_active_seconds"] if exact_startup else
         row["replay_released_at"] - row["vm_launched_at"] + row["active_replay_seconds"]),
        ("Arrival to completion", lambda row: row["end_to_end_seconds"]),
    ]
    fig, grid = plt.subplots(2, 2, figsize=(10, 6), sharey=True)
    axes = grid.ravel()
    for ax, (title, measure) in zip(axes, metrics):
        series = {case: sorted(map(measure, rows)) for case, rows in incoming.items()}
        right = 1.05 * max(max(values) for values in series.values())
        for (name, values), style in zip(series.items(), ("-", "--", "-.", ":")):
            ax.step([0, *values, right], [0, *(i / len(values) for i in range(1, len(values) + 1)), 1],
                    where="post", linestyle=style, label=labels[name])
        ax.set(title=title, xlabel="Seconds")
        ax.grid(alpha=0.25)
    axes[0].set(ylabel="Fraction of incoming sessions", yticks=[0, 1 / 3, 2 / 3, 1])
    axes[2].set_ylabel("Fraction of incoming sessions")
    axes[0].set_yticklabels(["0", "1/3", "2/3", "1"])
    fig.legend(*axes[0].get_legend_handles_labels(), loc="lower center", ncol=2, frameon=False)
    fig.tight_layout(rect=(0, 0.15, 1, 1))
    output = run_dir / "incoming-session-cdf.png"
    fig.savefig(output, dpi=180)
    plt.close(fig)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    print(plot_incoming(args.run_dir))


if __name__ == "__main__":
    main()
