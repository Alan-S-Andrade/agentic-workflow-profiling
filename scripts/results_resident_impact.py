"""Measure each resident's latency change in paired results replay trials."""
import json
from statistics import fmean

from results_workload_slo import score_session


def read_events(output_dir):
    return [json.loads(line) for line in (output_dir / "admission.jsonl").read_text().splitlines()]


def turn_intervals(output_dir, arrival, stop_time):
    path = output_dir / "turn-arrivals.jsonl"
    if not path.exists():
        return {}
    times = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        at = row["monotonic_seconds"]
        if arrival <= at <= stop_time:
            times.setdefault(row["turn"], at)
    return {turn: times[turn + 1] - started for turn, started in times.items()
            if turn + 1 in times}


def resident_observations(output_dir):
    events = read_events(output_dir)
    arrival = next(row for row in events if row["event"] == "capacity_arrival")
    admissions = {row["session"]: row for row in events if row["event"] == "admit"}
    results = {}
    for row in events:
        if row["event"] not in ("exit", "cutoff", "memory_guard_stop") or row["session"] not in arrival["residents"]:
            continue
        session = row["session"]
        outcome = row["event"]
        if outcome == "exit":
            outcome = "failed" if row["returncode"] else "completed"
        end = row.get("observed_at_seconds", row["elapsed_seconds"])
        stop_time = row["monotonic_seconds"] - row["elapsed_seconds"] + end
        results[session] = {"outcome": outcome, "remaining_seconds": end - arrival["elapsed_seconds"],
                            "session_elapsed_seconds": row["session_elapsed_seconds"],
                            "intervals": turn_intervals(output_dir / admissions[session]["output"],
                                                        arrival["monotonic_seconds"], stop_time)}
    return arrival, results


def compare_residents(output_dir, control, treatment, *, slo_seconds=None):
    report = {"workload": control["workload"], "valid": False}
    if slo_seconds is not None:
        report["slo_seconds"] = slo_seconds
    control_dir = output_dir / "control"
    treatment_dir = output_dir / "extra-arrival"
    if not control["capacity_arrival_recorded"]:
        report["reason"] = "control did not reach resident capacity"
    elif treatment is None or treatment["interrupted"]:
        report["reason"] = "matched experiment interrupted or a control guest failed"
    elif not treatment["extra_admitted"] or treatment["invalid_pair"]:
        report["reason"] = "matched cohort or capacity unavailable at the extra arrival"
    else:
        treatment_events = read_events(treatment_dir)
        extra = next(row for row in treatment_events if row["event"] == "admit" and row["extra"])
        extra_output = treatment_dir / extra["output"]
        if extra["session"] in treatment["failed_sessions"] or not (extra_output / "turn-arrivals.jsonl").is_file():
            report["reason"] = "extra guest failed or did not begin trace replay"
        else:
            control_arrival, baseline = resident_observations(control_dir)
            treatment_arrival, with_extra = resident_observations(treatment_dir)
            if (control_arrival["residents"] != treatment_arrival["residents"]
                    or baseline.keys() != with_extra.keys() or baseline.keys() != control_arrival["residents"].keys()):
                raise RuntimeError("resident outcomes do not match the paired cohort")
            residents = []
            for session, node in sorted(control_arrival["residents"].items()):
                a, b = baseline[session], with_extra[session]
                intervals = [{"from_turn": turn, "control_seconds": a["intervals"][turn],
                              "treatment_seconds": b["intervals"][turn],
                              "delta_seconds": b["intervals"][turn] - a["intervals"][turn]}
                             for turn in sorted(a["intervals"].keys() & b["intervals"].keys())]
                completed = a["outcome"] == b["outcome"] == "completed"
                result = {"session": session, "node": node,
                                  "control_outcome": a["outcome"], "treatment_outcome": b["outcome"],
                                  "control_remaining_seconds": a["remaining_seconds"],
                                  "treatment_remaining_seconds": b["remaining_seconds"],
                                  "completion_delta_seconds": (b["remaining_seconds"] - a["remaining_seconds"]
                                                               if completed else None),
                                  "control_session_elapsed_seconds": a["session_elapsed_seconds"],
                                  "treatment_session_elapsed_seconds": b["session_elapsed_seconds"],
                                  "mean_turn_interval_delta_seconds": (fmean(row["delta_seconds"] for row in intervals)
                                                                       if intervals else None),
                                  "matched_turn_intervals": intervals}
                if slo_seconds is not None:
                    a_slo = score_session(a["outcome"], a["session_elapsed_seconds"], slo_seconds)
                    b_slo = score_session(b["outcome"], b["session_elapsed_seconds"], slo_seconds)
                    result.update(control_slo_status=a_slo, treatment_slo_status=b_slo,
                                  new_slo_violation=a_slo == "met" and b_slo == "violated")
                residents.append(result)
            valid = any(row["completion_delta_seconds"] is not None or row["matched_turn_intervals"]
                        for row in residents)
            report.update(valid=valid, extra_session=extra["session"], residents=residents)
            if not valid:
                report["reason"] = "no resident completed in both trials or had a matched turn interval"
    (output_dir / "resident-impact.json").write_text(json.dumps(report, indent=2) + "\n")
    return report["valid"]
