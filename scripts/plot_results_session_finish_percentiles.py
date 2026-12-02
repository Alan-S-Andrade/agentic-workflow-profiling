#!/usr/bin/env python3
"""Render the session finish percentile CSV as a compact Matplotlib table."""

import argparse
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt


WORKLOAD_LABELS = {
    "DABstep": "DABstep",
    "EnterpriseOps-Gym": "EnterpriseOps-Gym",
    "harvey-labs": "Harvey Labs",
    "mini-swe-agent": "mini-swe-agent",
    "tau2-bench": "tau2-bench",
    "terminal-bench": "Terminal-Bench",
}
SCENARIO_LABELS = {
    "active_only": "LLM + tool CPU",
    "with_user_delay": "Plus 3–5 min waits",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path,
                        default=Path("traces/results-tool-cpu-272/session-finish-percentiles.csv"))
    parser.add_argument("--output", type=Path,
                        help="PNG path (defaults beside the CSV)")
    args = parser.parse_args()

    with args.input.open(newline="") as stream:
        data = list(csv.DictReader(stream))
    if not data:
        parser.error(f"no rows in {args.input}")

    workloads = list(dict.fromkeys(row["workload"] for row in data))
    rows_by_key = {(row["workload"], row["scenario"]): row for row in data}
    columns = ["Workload", "Scenario", "Sessions", "P50 (min)", "P90 (min)",
               "P95 (min)", "P99 (min)"]
    cell_rows = []
    row_colors = []
    for index, workload in enumerate(workloads):
        for scenario in ("active_only", "with_user_delay"):
            row = rows_by_key.get((workload, scenario))
            if row is None:
                continue
            cell_rows.append([
                WORKLOAD_LABELS.get(workload, workload),
                SCENARIO_LABELS.get(scenario, scenario),
                row["sessions"],
                *(f"{float(row[f'p{p}_finish_seconds']) / 60:.1f}" for p in (50, 90, 95, 99)),
            ])
            base = "#f0f4f8" if index % 2 == 0 else "#ffffff"
            row_colors.append([base] * len(columns))

    fig, axis = plt.subplots(figsize=(12, max(4.0, 0.45 * len(cell_rows) + 1.8)))
    axis.axis("off")
    fig.suptitle("End-to-end session finish times", fontsize=16, fontweight="bold", y=0.98)
    fig.text(
        0.5, 0.925,
        "Active = recorded LLM inference + tool CPU; delayed = adds seeded 3–5 min waits between steps",
        ha="center", fontsize=10, color="#444444",
    )
    table = axis.table(
        cellText=cell_rows,
        colLabels=columns,
        cellColours=row_colors,
        colLoc="center",
        cellLoc="center",
        colWidths=[0.22, 0.24, 0.11, 0.105, 0.105, 0.105, 0.105],
        bbox=[0.02, 0.02, 0.96, 0.86],
    )
    table.auto_set_font_size(False)
    table.set_fontsize(9)
    for (row, _), cell in table.get_celld().items():
        if row == 0:
            cell.set_facecolor("#263b53")
            cell.set_text_props(color="white", weight="bold")
        cell.set_edgecolor("#cbd5df")
        cell.set_linewidth(0.6)

    output = args.output or args.input.with_suffix(".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=180, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(output)


if __name__ == "__main__":
    main()
