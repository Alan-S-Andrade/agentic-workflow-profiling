#!/usr/bin/env python3
"""Build workload SLOs from recorded steps and score results replay logs."""
import argparse
import json
import math
from pathlib import Path

from export_results_session_finish_percentiles import percentile, seconds, session_delay

POLICY = Path(__file__).with_name("results_workload_slos.json")


def forecast_session(elapsed_seconds, slo_seconds, *, remaining_inference_seconds,
                     remaining_tool_seconds, remaining_user_wait_seconds):
    """Forecast completion on the current placement from the unfinished work."""
    elapsed = seconds(elapsed_seconds, "elapsed session wall time")
    deadline = seconds(slo_seconds, "session SLO")
    remaining = (remaining_inference_seconds, remaining_tool_seconds, remaining_user_wait_seconds)
    known = [seconds(value, "remaining phase duration") for value in remaining if value is not None]
    projected = math.fsum((elapsed, *known)) if len(known) == len(remaining) else None
    return {"elapsed_seconds": elapsed,
            "remaining_inference_seconds": remaining_inference_seconds,
            "remaining_tool_seconds": remaining_tool_seconds,
            "remaining_user_wait_seconds": remaining_user_wait_seconds,
            "projected_completion_seconds": projected,
            "projected_slack_seconds": deadline - projected if projected is not None else None,
            "predicted_miss": projected > deadline if projected is not None else None,
            "deadline_crossed": elapsed > deadline}


def build_slos(catalog, results, seed):
    workloads = {}
    for row in json.loads((catalog / "inventory.json").read_text()):
        manifest = json.loads((catalog / row["manifest"]).read_text())
        workload, session, events = manifest["workload"], manifest["session"], manifest["events"]
        if workload == "terminal-bench":
            timing = results / Path(session).with_name("timing.jsonl")
            recorded = [json.loads(line) for line in timing.read_text().splitlines()]
            active = sum(seconds(event["seconds"], session) for event in recorded
                         if event["kind"] in ("llm_seconds", "tool_seconds"))
        else:
            active = sum(seconds(event["seconds"] if event["kind"] == "inference" else
                                 event["recorded_elapsed_seconds"], session) for event in events)
        gaps = max(0, len({event["step"] for event in events}) - 1)
        paced = active + session_delay(session, gaps, seed, 180, 300)
        workloads.setdefault(workload, []).append((active, paced))

    return {"wait_seconds": [180, 300], "seed": seed, "percentile_method": "nearest rank",
            "workloads": {workload: {"sessions": len(samples),
                                     "active_p90_seconds": round(percentile([a for a, _ in samples], 90), 6),
                                     "slo_seconds": round(percentile([b for _, b in samples], 90), 6)}
                          for workload, samples in sorted(workloads.items())}}


def score_session(outcome, elapsed, slo_seconds):
    if elapsed > slo_seconds:
        return "violated"
    if outcome == "completed":
        return "met"
    return outcome


def score_run(output_dir, slo_seconds):
    events = [json.loads(line) for line in (output_dir / "admission.jsonl").read_text().splitlines()
              if line.endswith("}")]
    admitted, observations = {}, {}
    for row in events:
        kind = row["event"]
        if kind == "admit":
            admitted[row["session"]] = row
        elif kind in ("exit", "cutoff", "memory_guard_stop"):
            outcome = kind
            if kind == "exit":
                outcome = "failed" if row["returncode"] else "completed"
            observations[row["session"]] = outcome, row["session_elapsed_seconds"]
    sessions = []
    for session, row in admitted.items():
        elapsed = events[-1]["elapsed_seconds"] - row["admitted_at_seconds"]
        outcome, elapsed = observations.get(session, ("running", elapsed))
        sessions.append({"session": session, "node": row["node"], "extra": row.get("extra", False),
                         "outcome": outcome, "observed_seconds": elapsed,
                         "slo_status": score_session(outcome, elapsed, slo_seconds)})
    return {"workload": events[0]["workload"], "slo_seconds": slo_seconds, "sessions": sessions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    build = modes.add_parser("build")
    build.add_argument("--trace-catalog", type=Path, required=True)
    build.add_argument("--recorded-results", type=Path, required=True)
    build.add_argument("--seed", type=int, default=42)
    score = modes.add_parser("score")
    score.add_argument("run_dir", type=Path)
    score.add_argument("--policy", type=Path, default=POLICY)
    args = parser.parse_args()
    if args.mode == "build":
        result = build_slos(args.trace_catalog, args.recorded_results, args.seed)
    else:
        with (args.run_dir / "admission.jsonl").open() as log:
            workload = json.loads(log.readline())["workload"]
        policy = json.loads(args.policy.read_text())
        result = score_run(args.run_dir, policy["workloads"][workload]["slo_seconds"])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
