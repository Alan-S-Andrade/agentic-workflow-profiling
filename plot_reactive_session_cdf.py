#!/usr/bin/env python3
"""Compare session completion times from a completed reactive placement run."""
import argparse
import json
import math
from pathlib import Path


LABELS = {
    "remote-compute": "Node 1 RAM and CPUs",
    "demote": "Demote, then admit on node 0",
    "local-compute": "Node 1 RAM, node 0 CPUs",
}
METRICS = {
    "end_to_end_seconds": "Request to final replay turn (s)",
    "vm_launch_to_completion_seconds": "VM launch to final replay turn (s)",
    "active_replay_seconds": "Tool execution and inference time (s)",
}


def percentiles(durations):
    ordered = sorted(durations)
    return {f"p{p}_seconds": ordered[math.ceil(p * len(ordered) / 100) - 1]
            for p in (50, 90, 99)}


def active_replay_from_history(case_dir):
    """Reconstruct active time in older runs from complete turn and tool logs."""
    turns = {}
    tools = {}
    for name, records, fields in (
        ("turn-history.jsonl", turns, ("session", "turn")),
        ("tool-timings.jsonl", tools, ("session", "turn", "action")),
    ):
        with (case_dir / name).open() as stream:
            for line in stream:
                row = json.loads(line)
                key = tuple(row[field] for field in fields)
                if key in records:
                    raise ValueError(f"duplicate telemetry for {key} in {case_dir / name}")
                records[key] = row

    durations = {}
    for (session, turn), row in sorted(turns.items()):
        if turn != durations.get(session, (0, 0.0))[0] + 1:
            raise ValueError(f"missing turn telemetry for session {session} in {case_dir}")
        expected = [(session, turn, action) for action in range(1, row["tool_commands"] + 1)]
        if any(key not in tools for key in expected):
            raise ValueError(f"missing tool telemetry for session {session}, turn {turn} in {case_dir}")
        seconds = row["inference_elapsed_seconds"] + sum(tools[key]["guest_seconds"] for key in expected)
        durations[session] = (turn, durations.get(session, (0, 0.0))[1] + seconds)
    return {session: value[1] for session, value in durations.items()}


def plot_comparison(run_dir, metric="end_to_end_seconds", *, include_control=False,
                    historical_unloaded_p50=None, unloaded_summary=None, previous_results=None):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    labels = LABELS
    source = "comparison.json"
    if include_control:
        labels = {"remote-compute": "I. Node 1 RAM and CPUs",
                  "demote": "II. Demote (promotion on)",
                  "local-compute": "III. Node 1 RAM, node 0 CPUs",
                  "demote-no-promotion": "IV. Demote (promotion off)"}
        source = "comparison-with-control.json"
    results = json.loads((run_dir / source).read_text())
    cases = {case["case"]: case for case in results}
    if len(results) != len(labels) or cases.keys() != labels.keys():
        raise ValueError(f"{source} must contain all {len(labels)} completed cases")
    reference = None
    series = {}
    for name in labels:
        case = cases[name]
        sessions = sorted(case["sessions"], key=lambda row: row["session"])
        ids = [(row["session"], row["instance_id"]) for row in sessions]
        if not ids or len(set(ids)) != len(ids) or (reference is not None and ids != reference):
            raise ValueError("mechanisms must contain the same completed sessions")
        reference = ids
        durations = []
        history = None
        if metric == "active_replay_seconds" and any(metric not in row for row in sessions):
            history = active_replay_from_history(run_dir / name)
        for index, row in enumerate(sessions):
            if metric in row:
                duration = row[metric]
            elif metric == "active_replay_seconds":
                duration = history.get(row["session"])
            elif metric == "end_to_end_seconds":
                start = case["arrival_at"] if index == len(sessions) - 1 else case["baseline_released_at"]
                duration = row["replay_finished_at"] - start
            else:
                sandbox = run_dir / name / "vms" / f"session-{row['session']:03d}" / "sandbox.json"
                start = row.get("vm_launched_at")
                if start is None:
                    start = json.loads(sandbox.read_text())["launched_at"]
                duration = row["replay_finished_at"] - start
            if duration is None or not math.isfinite(duration) or duration < 0:
                raise ValueError(f"invalid duration for {name}, session {row['session']}")
            durations.append(duration)
        series[name] = sorted(durations)

    count = len(reference)
    stats = {name: percentiles(durations) for name, durations in series.items()}
    unload = None
    if unloaded_summary is not None:
        if metric != "vm_launch_to_completion_seconds":
            raise ValueError("the unloaded summary measures VM launch to completion")
        summary = json.loads(unloaded_summary.read_text())
        by_id = {row["instance_id"]: row["end_to_end_seconds"] for row in summary["samples"]}
        if len(summary["samples"]) != count or by_id.keys() != {instance for _, instance in reference}:
            raise ValueError("unloaded control must contain the same completed traces")
        unload = sorted(by_id.values())
        if any(not math.isfinite(value) or value < 0 for value in unload):
            raise ValueError("unloaded control contains an invalid duration")
    slo_counts = {name: cases[name].get("session_slo") for name in series}
    show_slo = all(row is not None and row["metric"] == metric for row in slo_counts.values())
    # With equal cohort sizes, comparing every sorted latency is equivalent
    # to comparing the empirical CDFs at every latency threshold.
    dominant = [name for name, times in series.items()
                if all(all(a <= b for a, b in zip(times, other)) and times != other
                       for other_name, other in series.items() if other_name != name)]
    fig, (ax, table_ax) = plt.subplots(2, 1, figsize=(8.6, 6.4),
                                      gridspec_kw={"height_ratios": [4, 1]}, constrained_layout=True)
    ranges = list(series.values())
    if unload is not None:
        ranges.append(unload)
    xmin = min(times[0] for times in ranges)
    xmax = max(times[-1] for times in ranges)
    pad = max(1, (xmax - xmin) * 0.035)
    cdf_y = [0, *(i / count for i in range(1, count + 1)), 1]
    for (name, times), style in zip(series.items(), ("-", "--", "-.", ":")):
        ax.step([max(0, xmin - pad), *times, xmax + pad], cdf_y,
                where="post", label=labels[name], linestyle=style, linewidth=2)
    if unload is not None:
        ax.step([max(0, xmin - pad), *unload, xmax + pad], cdf_y, where="post",
                color="black", label="Unloaded node 0 (one VM at a time)", linewidth=2)
    ax.set(title=f"SWE-bench session completion | {count} matched sessions per mechanism",
           xlabel=METRICS[metric], ylabel="Sessions completed", ylim=(-0.02, 1.03))
    ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
    ax.grid(alpha=0.25)
    if historical_unloaded_p50 is not None:
        ax.axvline(historical_unloaded_p50, color="#555555", linestyle=(0, (3, 2)),
                   label=f"Historical unloaded P50 ({historical_unloaded_p50:g} s)")
    if show_slo:
        deadlines = {row["deadline_seconds"] for row in slo_counts.values()}
        if len(deadlines) != 1:
            raise ValueError("mechanisms must use the same session SLO deadline")
        deadline = deadlines.pop()
        ax.axvline(deadline, color="#555555", linewidth=1.2, linestyle=":",
                   label=f"SLO {deadline:g} s")
    ax.legend(loc="lower right")
    table_ax.axis("off")
    table_rows = [[labels[name], *(f"{stats[name][f'p{p}_seconds']:.2f}"
                                  for p in (50, 90, 99))] for name in series]
    columns = ["Mechanism", "P50 (s)", "P90 (s)", "P99 (s)"]
    if show_slo:
        columns.append("Within SLO")
        for name, row in zip(series, table_rows):
            row.append(f"{slo_counts[name]['sessions_met']}/{count}")
    if unload is not None:
        unloaded_stats = percentiles(unload)
        unloaded_row = ["Unloaded node 0", *(f"{value:.2f}" for value in unloaded_stats.values())]
        if show_slo:
            unloaded_row.append("—")
        table_rows.append(unloaded_row)
    table_ax.table(cellText=table_rows, colLabels=columns,
                   colWidths=[0.4, 0.15, 0.15, 0.15, 0.15] if show_slo else [0.55, 0.15, 0.15, 0.15],
                   cellLoc="center", loc="center")
    suffix = {"end_to_end_seconds": "", "vm_launch_to_completion_seconds": "-vm-launch",
              "active_replay_seconds": "-active"}[metric]
    if include_control:
        suffix += "-with-control"
    if unload is not None:
        suffix += "-and-unloaded"
    output = run_dir / f"session-latency-cdf{suffix}.png"
    fig.savefig(output, dpi=180)
    plt.close(fig)
    report = {"metric": metric, "sessions_per_mechanism": count, "percentile_method": "nearest rank",
              "mechanisms": stats, "dominates_all_at_every_latency_threshold": dominant}
    if historical_unloaded_p50 is not None:
        report["historical_unloaded_p50_seconds"] = historical_unloaded_p50
        report["historical_reference"] = "Different traces, artifact source, and inference timing"
    if show_slo:
        report["session_slo_by_mechanism"] = slo_counts
    if unload is not None:
        report["unloaded_node0"] = unloaded_stats
        report["completion_timestamps"] = {
            "reactive": "Host observes VM exit, including any delay while the controller is busy",
            "unloaded": "Guest records final replay turn completion",
        }
        report["minus_unloaded_seconds"] = {
            name: {key: value - unloaded_stats[key] for key, value in row.items()}
            for name, row in stats.items()}
    if previous_results is not None:
        previous = {case["case"]: case["sessions"] for case in previous_results}
        previous_stats = {}
        for name in stats:
            rows = sorted(previous[name], key=lambda row: row["session"])
            if [(row["session"], row["instance_id"]) for row in rows] != reference:
                raise ValueError("previous run must contain the same reactive sessions")
            values = [row[metric] for row in rows]
            if all(value is not None for value in values):
                previous_stats[name] = percentiles(values)
        report["previous_run"] = previous_stats
        report["minus_previous_seconds"] = {
            name: {key: value - previous_stats[name][key] for key, value in stats[name].items()}
            for name in previous_stats}
    output.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    return output


def plot_case_slo_cdfs(run_dir):
    """Write an SLO CDF beside each completed case's summary."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    cases = []
    right_by_metric = {}
    for path in sorted(run_dir.glob("*/summary.json")):
        result = json.loads(path.read_text())
        slo = result["session_slo"]
        metric = slo["metric"]
        sessions = sorted(result["sessions"], key=lambda row: row["session"])
        resident_count = len(sessions) - slo["incoming_sessions_tested"]
        groups = [("All sessions", sessions)]
        if 0 < resident_count < len(sessions):
            groups += [("Residents", sessions[:resident_count]), ("New arrivals", sessions[resident_count:])]
        series = []
        for label, rows in groups:
            values = sorted(row[metric] for row in rows if row.get(metric) is not None)
            if any(not math.isfinite(value) or value < 0 for value in values):
                raise ValueError(f"invalid {metric} duration in {path}")
            series.append((label, len(rows), values))
        right_by_metric[metric] = max(right_by_metric.get(metric, 0), slo["deadline_seconds"],
                                      max(series[0][2], default=0))
        cases.append((path.parent, slo, series))

    outputs = []
    for case_dir, slo, series in cases:
        metric = slo["metric"]
        right = 1.05 * right_by_metric[metric]
        fig, ax = plt.subplots(figsize=(6.4, 3.8), constrained_layout=True)
        for (label, total, values), style in zip(series, ("-", "--", "-.")):
            if values:
                label += f" (n={total})" if len(values) == total else f" ({len(values)}/{total} measured)"
                ax.step([0, *values, right], [0, *(i / len(values) for i in range(1, len(values) + 1)), 1],
                        where="post", label=label, linestyle=style, linewidth=1.8)
        deadline = slo["deadline_seconds"]
        ax.axvline(deadline, linestyle=":", color="black", label=f"SLO {deadline:g} s")
        ax.set(title=f"{case_dir.name}\n{slo['sessions_met']}/{slo['sessions_tested']} sessions within SLO",
               xlabel=METRICS[metric], ylabel="Fraction of measured sessions",
               xlim=(0, right), ylim=(-0.02, 1.03))
        ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
        ax.grid(alpha=0.25)
        ax.legend(loc="lower right")
        output = case_dir / "session-slo-cdf.png"
        fig.savefig(output, dpi=180)
        plt.close(fig)
        outputs.append(output)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="directory containing comparison.json")
    parser.add_argument("--metric", choices=METRICS, default="end_to_end_seconds")
    parser.add_argument("--include-control", action="store_true",
                        help="plot all four cases from comparison-with-control.json")
    parser.add_argument("--historical-unloaded-p50", type=float, metavar="SECONDS",
                        help="mark the historical unloaded VM launch-to-completion P50")
    parser.add_argument("--unloaded-summary", type=Path,
                        help="overlay a matched serial session-timing-summary.json")
    parser.add_argument("--per-case", action="store_true",
                        help="write one CDF per completed case using its configured SLO metric and deadline")
    args = parser.parse_args()
    if args.per_case:
        outputs = plot_case_slo_cdfs(args.run_dir)
        if not outputs:
            parser.error(f"no completed case summaries under {args.run_dir}")
        for output in outputs:
            print(output)
        return
    reference = args.historical_unloaded_p50
    if (reference is not None or args.unloaded_summary) and args.metric != "vm_launch_to_completion_seconds":
        parser.error("unloaded references require --metric vm_launch_to_completion_seconds")
    if reference is not None and (not math.isfinite(reference) or reference <= 0):
        parser.error("--historical-unloaded-p50 must be a positive finite duration")
    print(plot_comparison(args.run_dir, args.metric, include_control=args.include_control,
                          historical_unloaded_p50=reference, unloaded_summary=args.unloaded_summary))


if __name__ == "__main__":
    main()
