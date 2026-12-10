#!/usr/bin/env python3
"""Compare flooded session times with the recorded workload baselines."""

import csv
import json
import math
from collections import Counter
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter

from results_dynamic_placement import Progress, phase_profile
from results_workload_slo import POLICY


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "results" / "flooded-migration"
CATALOG = ROOT / "traces" / "results-inference-catalog"
RUNS = {
    "DABstep": Path("/var/tmp/DABstep-dynamic.3b8eyj5e/results/DABstep"),
    "tau2-bench": Path("/var/tmp/tau2-bench-dynamic.wjsyj11r/results/tau2-bench"),
    "mini-swe-agent": Path("/var/tmp/mini-swe-agent-dynamic.fklgr7j1/results/mini-swe-agent"),
}
COLORS = dict(zip(RUNS, ("#2463a6", "#b65b0c", "#25775c")))
PROJECTED_WORKLOADS = {"tau2-bench", "mini-swe-agent"}
METRICS = {
    "candidates": "Total agents in cohort",
    "admitted": "Agents admitted",
    "after_pressure": "New agents admitted after pressure",
    "pending": "Never admitted",
    "completed": "Completed",
    "failed": "Failed or stopped by memory guard",
    "cutoff": "Cut off at end of run",
    "met": "Met SLO",
    "violated": "Observed SLO misses",
    "cutoff_before_slo": "Cut off before SLO",
    "ram_promotions": "RAM promotions (node 1 → 0)",
    "ram_demotions": "RAM demotions (node 0 → 1)",
    "cpu_promotions": "CPU-only promotions",
    "cpu_demotions": "CPU-only demotions",
    "spill": "Successful disk spills",
    "restore": "Successful disk restores",
    "move_errors": "Move errors",
    "spill_errors": "Spill errors",
    "restore_errors": "Restore errors",
    "unconfirmed": "Placement requests without a logged result",
}


def read_json(path):
    return json.loads(path.read_text())


def summarize_run(workload, run_dir, manifests, deadline):
    admissions, placement = {}, {}
    forecasts = {}
    counts = Counter()
    pressure_reached = False
    requests = Counter()
    with (run_dir / "admission.jsonl").open() as log:
        for line in log:
            row = json.loads(line)
            event = row["event"]
            if event == "start":
                counts["candidates"] = row["candidates"]
                network_delay = row["network_delay_seconds"]
            elif event == "pressure_reached":
                pressure_reached = True
            elif event == "admit":
                session = row["session"]
                admissions[session] = row
                placement[session] = (row["node"], row["node"])
                counts["after_pressure"] += pressure_reached
            elif event == "placement_request":
                requests[row["session"], row["action"]] += 1
            elif event == "placement_forecast":
                estimate = row["projected_completion_seconds"]
                if estimate is not None:
                    forecasts[row["session"]] = estimate
            elif event == "placement_result":
                session, action = row["session"], row["action"]
                requests[session, action] -= 1
                previous_cpu, previous_ram = placement[session]
                cpu, ram = placement[session] = row["cpu_node"], row["memory_node"]
                if row["error"]:
                    counts[f"{action}_errors"] += 1
                elif action != "move":
                    counts[action] += 1
                elif ram != previous_ram:
                    counts["ram_promotions" if ram == 0 else "ram_demotions"] += 1
                elif cpu != previous_cpu:
                    counts["cpu_promotions" if cpu == 0 else "cpu_demotions"] += 1
                else:
                    raise ValueError(f"Successful move left placement unchanged for {session}")

    counts["unconfirmed"] = sum(requests.values())
    counts["admitted"] = len(admissions)
    counts["pending"] = counts["candidates"] - counts["admitted"]

    report = read_json(run_dir / "slo-results.json")
    rows = []
    for entry in report["sessions"]:
        session = entry["session"]
        outcome = entry["outcome"]
        admission = admissions[session]
        phases = phase_profile(manifests[session], ROOT / "results", network_delay)
        baseline = math.fsum(seconds for _, seconds in Progress(run_dir, phases, admission["seed"]).phases)
        observed = entry["observed_seconds"]
        projected = forecasts.get(session) if outcome == "cutoff" else None
        if projected is not None and projected < observed:
            projected = None
        counts[outcome if outcome in ("completed", "cutoff") else "failed"] += 1
        status = entry["slo_status"]
        if status in ("met", "violated"):
            counts[status] += 1
        elif status == "cutoff":
            counts["cutoff_before_slo"] += 1
        rows.append({
            "workload": workload, "session": session, "outcome": outcome, "slo_status": status,
            "baseline_seconds": baseline, "observed_seconds": observed, "normal_slo_seconds": deadline,
            "completion_delta_seconds": observed - baseline if outcome == "completed" else None,
            "cutoff_delta_lower_bound_seconds": observed - baseline if outcome == "cutoff" else None,
            "projected_completion_seconds": projected,
        })
    return counts, rows


def plot_cdf(axis, samples, color, *, start, end, denominator=None, linestyle="-", mark_end=False):
    ordered = sorted(samples)
    if not ordered:
        return
    total = denominator or len(ordered)
    x = [start, *ordered, end]
    y = [count / total for count in range(len(ordered) + 1)]
    y.append(y[-1])
    axis.step(x, y, where="post", color=color, linestyle=linestyle, linewidth=2.0)
    if mark_end:
        axis.plot(end, y[-1], marker="o", color=color, markersize=3)


def plot_workload(workload, rows, deadline):
    color = COLORS[workload]
    completed = [row for row in rows if row["outcome"] == "completed"]
    observed_times = [row["observed_seconds"] / 60 for row in completed]
    projected_times = [row["projected_completion_seconds"] / 60 for row in rows
                       if row["projected_completion_seconds"] is not None
                       and workload in PROJECTED_WORKLOADS]
    baseline_times = [row["baseline_seconds"] / 60 for row in rows]
    observation_end = max(row["observed_seconds"] for row in rows) / 60
    deadline_minutes = deadline / 60
    completion_end = max(deadline_minutes, observation_end, *baseline_times, *projected_times) * 1.04
    deltas = [row["completion_delta_seconds"] / 60 for row in completed]
    change_start, change_end = min(0, *deltas) - 2, max(0, *deltas) + 2

    fig, (completion, change) = plt.subplots(1, 2, figsize=(11.5, 5.6))
    fig.subplots_adjust(left=0.09, right=0.98, top=0.75, bottom=0.24, wspace=0.32)
    fig.suptitle(f"{workload} · Agent completion under flooded placement", fontsize=17, y=0.96)
    fig.text(0.5, 0.88, f"{len(completed)} of {len(rows)} admitted agents completed",
             ha="center", fontsize=11, color="#424a53")
    completion.set_xlim(0, completion_end)
    change.set_xlim(change_start, change_end)
    plot_cdf(completion, baseline_times, "#626b75", start=0, end=completion_end, linestyle="--")
    if projected_times:
        plot_cdf(completion, observed_times + projected_times, color, start=0, end=completion_end,
                 denominator=len(rows), linestyle="-.")
    else:
        plot_cdf(completion, observed_times, color, start=0, end=observation_end,
                 denominator=len(rows), mark_end=True)
    plot_cdf(change, deltas, color, start=change_start, end=change_end)
    completion.axvline(deadline_minutes, color="#424a53", linestyle=":", linewidth=1.5)
    completion.set(title="Session time vs. the normal SLO",
                   xlabel="Session time from admission (minutes)",
                   ylabel="Cumulative share of admitted agents")
    change.axvline(0, color="#424a53", linestyle=":", linewidth=1.5)
    change.set(title="Per-agent change in completion time",
               xlabel="Flooded run minus trace baseline (minutes)",
               ylabel="Cumulative share of completed agents")
    for ax in (completion, change):
        ax.set_ylim(0, 1.03)
        ax.yaxis.set_major_formatter(PercentFormatter(1))
    legend = [
        Line2D([], [], color="#626b75", linestyle="--", label="Trace baseline"),
        Line2D([], [], color=color, linestyle="-", label="Flooded run (observed)"),
        Line2D([], [], color="#424a53", linestyle=":", label=f"Normal SLO ({deadline_minutes:.1f} min)"),
    ]
    note = ("The baseline uses recorded inference and tool times, the same seeded user waits, "
            "and the run’s 25 ms inference delay.")
    if projected_times:
        legend[1] = Line2D([], [], color=color, linestyle="-.", label="Flooded run + forecast")
        note = (f"The flooded curve combines measured completions with the last logged forecasts "
                f"for {len(projected_times)} cutoff agents.")
    fig.legend(handles=legend, loc="upper center", bbox_to_anchor=(0.5, 0.85),
               ncol=len(legend), frameon=False, fontsize=10)
    fig.text(0.09, 0.090, note, fontsize=9, color="#424a53")
    fig.text(0.09, 0.055,
             "Cutoffs and failures remain in the denominator on the left. The right shows exact differences for completed agents.",
             fontsize=9, color="#424a53")
    fig.savefig(OUTPUT / f"{workload.lower()}-completion-cdf.png", dpi=200, facecolor="white")
    plt.close(fig)


def write_csv(path, columns, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def write_operations_table(summaries):
    write_csv(OUTPUT / "operations.csv", ["workload", *METRICS],
              ({"workload": workload, **{key: counts[key] for key in METRICS}}
               for workload, counts in summaries.items()))
    lines = [
        "# Flooded migration operations", "",
        "| Metric | " + " | ".join(summaries) + " |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key, label in METRICS.items():
        lines.append(f"| {label} | " + " | ".join(str(counts[key]) for counts in summaries.values()) + " |")
    lines.extend([
        "",
        "New agents are sessions admitted after the first pressure marker. Placement counts are actions, so a VM can count more than once.",
        "Promotions and demotions count live moves. Restores are tracked in their own row, including restores onto a different NUMA node.",
        "A cutoff before the deadline leaves that session’s SLO outcome unknown.",
    ])
    (OUTPUT / "operations.md").write_text("\n".join(lines) + "\n")


def plot_operations_table(summaries, policy):
    workloads = list(summaries)

    def metric(key):
        return [METRICS[key], *(str(summaries[w][key]) for w in workloads)]

    slo_rates = [f"{counts['met']} / {counts['admitted']} ({counts['met'] / counts['admitted']:.1%})"
                 for counts in summaries.values()]
    rows = [
        ["Admissions", "", "", ""],
        *(metric(key) for key in ("candidates", "admitted", "after_pressure", "pending")),
        ["Completion and SLO outcomes", "", "", ""],
        ["Normal SLO deadline", *(f"{policy[w]['slo_seconds'] / 60:.1f} min" for w in workloads)],
        metric("completed"),
        ["Met SLO / admitted", *slo_rates],
        *(metric(key) for key in ("violated", "cutoff_before_slo", "failed", "cutoff")),
        ["Placement operations", "", "", ""],
    ]
    rows.extend(metric(key) for key in (
        "ram_promotions", "ram_demotions", "cpu_promotions", "cpu_demotions", "spill",
        "restore", "move_errors", "spill_errors", "restore_errors", "unconfirmed",
    ))

    fig, ax = plt.subplots(figsize=(11.5, 10))
    fig.patch.set_facecolor("white")
    ax.set_position((0.04, 0.11, 0.92, 0.78))
    ax.axis("off")
    fig.text(0.04, 0.959, "Flooded migration experiments", fontsize=22, weight="bold", color="#162b3b")
    fig.text(0.04, 0.925, "Agent outcomes, SLO attainment, and placement operations",
             fontsize=12, color="#465969")
    headers = ["Metric", *(f"{w}\nObserved" for w in workloads)]
    table = ax.table(cellText=rows, colLabels=headers, colWidths=[0.45, 0.18, 0.18, 0.19],
                     cellLoc="center", bbox=[0, 0, 1, 1])
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    sections = {i for i, row in enumerate(rows, 1) if not row[1]}
    for (i, j), cell in table.get_celld().items():
        cell.set_edgecolor("white")
        cell.set_linewidth(0.8)
        cell.set_facecolor("#f3f6f8" if i % 2 else "white")
        cell.get_text().set_color("#162b3b")
        if j == 0:
            cell.get_text().set_ha("left")
            cell.PAD = 0.032
        if i == 0:
            cell.set_facecolor("#223d51")
            cell.get_text().set_color("white")
            cell.get_text().set_weight("bold")
            cell.set_height(cell.get_height() * 1.52)
        elif i in sections:
            cell.set_facecolor("#e0e9f0")
            cell.get_text().set_weight("bold")
        elif rows[i - 1][0] == "Met SLO / admitted":
            cell.get_text().set_weight("bold")
    fig.text(0.04, 0.071,
             "Cutoffs before the SLO leave the outcome unresolved. All admitted agents count in the denominator.",
             fontsize=9, color="#465969")
    fig.text(0.04, 0.046,
             "New agents were admitted after the first pressure marker. Placement counts are actions and can repeat for a VM.",
             fontsize=9, color="#465969")
    fig.savefig(OUTPUT / "operations.png", dpi=200)
    plt.close(fig)


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    policy = read_json(POLICY)["workloads"]
    manifests = {row["session"]: CATALOG / row["manifest"]
                 for row in read_json(CATALOG / "inventory.json")}
    plt.style.use("seaborn-v0_8-whitegrid")
    summaries, results = {}, {}
    for workload, run_dir in RUNS.items():
        deadline = policy[workload]["slo_seconds"]
        summaries[workload], results[workload] = summarize_run(workload, run_dir, manifests, deadline)
        plot_workload(workload, results[workload], deadline)

    write_operations_table(summaries)
    plot_operations_table(summaries, policy)
    rows = [row for workload_rows in results.values() for row in workload_rows]
    write_csv(OUTPUT / "per-agent.csv", list(rows[0]), rows)


if __name__ == "__main__":
    main()
