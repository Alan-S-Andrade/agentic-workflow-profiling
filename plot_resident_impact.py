"""Compare paired resident completion times with and without extra arrivals."""
import json
import math
from statistics import fmean

from plot_reactive_session_cdf import percentiles


def plot_resident_impact(output, reference_dir, controls, treatments, resident_count, *, treatment_run=None):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    labels = {
        "remote-compute": "Node 1 RAM and CPUs",
        "demote": "Demote to node 1",
        "local-compute": "Node 1 RAM, node 0 CPUs",
        "mixed-placement": "Mixed placement",
    }
    colors = dict(zip(labels, ("C0", "C1", "C2", "C3")))
    stats = {}
    fig, (ax, table_ax) = plt.subplots(2, 1, figsize=(9.2, 6.4), constrained_layout=True,
                                       gridspec_kw={"height_ratios": [4, 1]})
    table_rows = []
    for treatment in treatments:
        case = treatment["case"]
        placement = case.removesuffix("-no-promotion")
        promotion = case == placement
        control_name = "resident-control-on" if promotion else "resident-control-off"
        label = f"{labels[placement]} (promotion {'on' if promotion else 'off'})"
        control = controls[control_name]
        before = sorted(control["sessions"], key=lambda row: row["session"])
        after = sorted((row for row in treatment["sessions"] if row["session"] <= resident_count),
                       key=lambda row: row["session"])
        if (len(before) != resident_count or len(after) != resident_count
                or len(treatment["sessions"]) != resident_count + 3):
            raise ValueError(f"{case} requires {resident_count} paired residents and three extra arrivals")
        samples = []
        for a, b in zip(before, after):
            if (a["session"], a["instance_id"]) != (b["session"], b["instance_id"]):
                raise ValueError(f"resident trace mismatch in {case}")
            control_time = a["replay_finished_at"] - control["baseline_resident_at"]
            treatment_time = b["replay_finished_at"] - treatment["baseline_resident_at"]
            if any(not math.isfinite(value) or value < 0 for value in (control_time, treatment_time)):
                raise ValueError(f"invalid time from capacity to resident completion in {case}")
            samples.append({
                "session": a["session"], "instance_id": a["instance_id"],
                "control_remaining_seconds": control_time,
                "treatment_remaining_seconds": treatment_time,
                "extra_remaining_seconds": treatment_time - control_time,
                "extra_launch_to_completion_seconds": (
                    b["vm_launch_to_completion_seconds"] - a["vm_launch_to_completion_seconds"]),
            })
        deltas = sorted(row["extra_remaining_seconds"] for row in samples)
        launch_deltas = [row["extra_launch_to_completion_seconds"] for row in samples]
        remaining_stats = {"mean_seconds": fmean(deltas), **percentiles(deltas)}
        stats[case] = {
            "control": control_name,
            "control_phase_counts_at_capacity": control["baseline_phase_counts"],
            "treatment_phase_counts_at_capacity": treatment["baseline_phase_counts"],
            "extra_remaining_seconds": remaining_stats,
            "extra_launch_to_completion_seconds": {"mean_seconds": fmean(launch_deltas),
                                                   **percentiles(launch_deltas)},
            "samples": samples,
        }
        if "incoming_placements" in treatment:
            stats[case]["incoming_placements"] = treatment["incoming_placements"]
        table_rows.append([label, *(f"{value:.2f}" for value in remaining_stats.values())])
        ax.step([deltas[0], *deltas], [0, *(i / resident_count for i in range(1, resident_count + 1))],
                where="post", color=colors[placement], linestyle="-" if promotion else "--",
                linewidth=2, label=label)

    ax.axvline(0, color="0.45", linewidth=1)
    ax.set(title=f"Impact of three extra arrivals on {resident_count} resident sessions",
           xlabel="Change in time from capacity to completion (s)", ylabel="Fraction of residents",
           ylim=(-0.02, 1.03))
    ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
    ax.grid(alpha=0.25)
    ax.legend(loc="best")
    table_ax.axis("off")
    table_ax.table(cellText=table_rows, colLabels=["Placement", "Mean (s)", "P50 (s)", "P90 (s)", "P99 (s)"],
                   colWidths=[0.52, 0.12, 0.12, 0.12, 0.12], cellLoc="center", loc="center")
    chart = output / "resident-impact-cdf.png"
    fig.savefig(chart, dpi=180)
    plt.close(fig)
    chart.with_suffix(".json").write_text(json.dumps({
        "reference_run": str(reference_dir), "treatment_run": str(treatment_run or reference_dir),
        "paired_residents_per_mechanism": resident_count,
        "measurement": "Time from both tiers reaching capacity to controller-observed exit. "
                       "Subtract the zero-arrival control from the three-arrival run for each resident. "
                       "Checkpoint I/O may delay exit observation.",
        "percentile_method": "nearest rank", "mechanisms": stats,
    }, indent=2) + "\n")
    return chart
