#!/usr/bin/env python3
"""Render the five tables in the tool family report as Matplotlib PNGs."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator, StrMethodFormatter


REPORT = Path(__file__).resolve().parents[1] / "traces/tool-side-profile/tool-family-analysis.json"
CPU_COLOR = "#246b91"
COUNT_COLOR = "#297e71"
GRID_COLOR = "#e1e7ed"


def family_labels(rows):
    return [row["family"].replace("_", " ").capitalize().replace(" api", " API")
            for row in rows]


def cpu_label(value):
    if 0 < value < 0.01:
        return "<0.01"
    return f"{value:.2f}"


def bars(ax, labels, values, heading, axis_label, color, *, annotations=None, whole=False):
    positions = range(len(labels))
    series = ax.barh(positions, values, color=color, height=0.62, zorder=3)
    ax.set_yticks(positions, labels)
    ax.set_ylim(len(labels) - 0.45, -0.55)
    ax.set_xlim(0, max(values) * 1.31)
    ax.set_title(heading, loc="left", fontsize=12, fontweight="bold", pad=12)
    ax.set_xlabel(axis_label)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color=GRID_COLOR)
    if whole:
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    labels = annotations if annotations is not None else [f"{value:,}" for value in values]
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.tick_params(length=0)
    ax.bar_label(series, labels=labels, padding=5, color="#263a49", fontsize=9)


def save(fig, output, filename, title, note):
    fig.suptitle(title, ha="left", x=0.02, y=0.98, fontsize=17, fontweight="bold")
    fig.text(0.02, 0.018, note, fontsize=9, color="#415569")
    fig.savefig(output / filename, dpi=180, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)


def plot_coverage(data, output):
    workloads = data["workloads"]
    labels = list(workloads)
    rows = list(workloads.values())
    fig, (sessions, actions, cpu) = plt.subplots(1, 3, figsize=(12.8, 3.7), sharey=True)
    fig.subplots_adjust(left=0.12, right=0.98, top=0.78, bottom=0.23, wspace=0.27)
    bars(sessions, labels, [row["sessions"] for row in rows], "Profile coverage", "Sessions",
         "#d9e4eb", whole=True,
         annotations=[f"{row['valid_profiles']} / {row['sessions']}" for row in rows])
    sessions.barh(range(len(rows)), [row["valid_profiles"] for row in rows],
                  height=0.62, color=CPU_COLOR, zorder=4)
    bars(actions, labels, [row["observed_tools"] for row in rows], "Tool actions", "Observed actions",
         COUNT_COLOR, whole=True)
    bars(cpu, labels, [row["cpu_seconds"] for row in rows], "Guest CPU", "CPU seconds",
         CPU_COLOR, annotations=[cpu_label(row["cpu_seconds"]) for row in rows])
    save(fig, output, "workload-coverage.png", "Profiling coverage by workload",
         f"{data['valid_profiles']} of {data['sample_size']} sessions had valid CPU profiles. "
         "Coverage labels show valid / sampled sessions. CPU sums use valid profiles.")


def plot_family_counts(rows, output, *, count_field, count_name, filename, title, note, total=None):
    labels = family_labels(rows)
    fig, (cpu, counts) = plt.subplots(1, 2, figsize=(11.8, 1.7 + len(rows) * 0.39), sharey=True)
    fig.subplots_adjust(left=0.18, right=0.98, top=0.82, bottom=0.17, wspace=0.24)
    cpu_annotations = [cpu_label(row["cpu_seconds"]) for row in rows]
    if total:
        shares = [100 * row["cpu_seconds"] / total for row in rows]
        share_labels = ["<0.1%" if 0 < value < 0.1 else f"{value:.1f}%" for value in shares]
        cpu_annotations = [f"{seconds}  ·  {share}" for seconds, share in zip(cpu_annotations, share_labels)]
    bars(cpu, labels, [row["cpu_seconds"] for row in rows], "Guest CPU", "CPU seconds",
         CPU_COLOR, annotations=cpu_annotations)
    bars(counts, labels, [row[count_field] for row in rows], count_name, count_name,
         COUNT_COLOR, whole=True)
    save(fig, output, filename, title, note)


def plot_workload_cpu(data, output):
    workloads = list(data["workloads"])
    rows = data["tool_call_families"]
    values = [[row["workloads"].get(workload, {}).get("cpu_seconds", 0)
               for workload in workloads] for row in rows]
    fig, ax = plt.subplots(figsize=(10.6, 5.9))
    fig.subplots_adjust(left=0.17, right=0.94, top=0.83, bottom=0.13)
    heatmap = ax.imshow(values, cmap="Blues", aspect="auto", vmin=0)
    ax.set_xticks(range(len(workloads)), workloads)
    ax.set_yticks(range(len(rows)), family_labels(rows))
    ax.tick_params(axis="both", length=0)
    ax.tick_params(axis="x", top=True, labeltop=True, bottom=False, labelbottom=False, pad=10)
    for spine in ax.spines.values():
        spine.set_visible(False)
    for y, row in enumerate(values):
        for x, value in enumerate(row):
            color = "white" if heatmap.norm(value) > 0.55 else "#263a49"
            ax.text(x, y, f"{value:.3f}" if value else "–", ha="center", va="center",
                    color=color, fontsize=10)
    fig.colorbar(heatmap, ax=ax, label="Guest CPU seconds", fraction=0.042, pad=0.035)
    save(fig, output, "tool-family-cpu-by-workload.png", "Tool-call CPU by family and workload",
         "CPU totals span all valid profiles for each workload. A dash marks zero seconds.")


def plot_python_operations(data, output):
    rows = data["python_operation_families"]
    fig, ax = plt.subplots(figsize=(9.4, 4.7))
    fig.subplots_adjust(left=0.23, right=0.98, top=0.80, bottom=0.21)
    bars(ax, family_labels(rows), [row["static_call_sites"] for row in rows],
         "Call sites by operation family", "Static call sites", COUNT_COLOR, whole=True)
    save(fig, output, "python-operation-families.png", "Python operation families",
         "Counts come from recovered Python source. They measure call sites, with no per-function CPU attribution.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=REPORT)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    output = args.output if args.output is not None else args.input.parent / "plots"
    output.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 10, "text.color": "#182c3c", "axes.labelcolor": "#415569",
                         "xtick.color": "#415569", "ytick.color": "#182c3c"})
    plot_coverage(data, output)
    plot_family_counts(data["tool_call_families"], output, count_field="actions",
                       count_name="Tool actions", filename="tool-call-families.png",
                       title="Tool-call families",
                       note="Each action has one primary family. CPU includes guest processes active during that action.",
                       total=data["total_guest_cpu_seconds"])
    plot_workload_cpu(data, output)
    plot_family_counts(data["process_families"], output, count_field="process_windows",
                       count_name="Process windows", filename="executable-families.png",
                       title="Executable families",
                       note="Executable families regroup the guest CPU from tool calls by executable.")
    plot_python_operations(data, output)


if __name__ == "__main__":
    main()
