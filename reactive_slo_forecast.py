"""Trace-based arrival-to-completion forecasts for the reactive benchmark."""
import math
import uuid
from concurrent.futures import ThreadPoolExecutor

from swebench_single_instance_experiment import post_json


def trace_profiles(endpoint, ids, max_turns):
    def read_profile(instance_id):
        inference = []
        commands = []
        session_id = f"slo-profile-{uuid.uuid4().hex}"
        for turn in range(1, max_turns + 1):
            response = post_json(endpoint, {"instance_id": instance_id,
                                            "session_id": session_id, "turn": turn}, 30)
            delay = float(response.get("inference_seconds") or 0)
            if not math.isfinite(delay) or delay < 0 or response.get("turn") != turn:
                raise RuntimeError(f"invalid trace timing for {instance_id}, turn {turn}")
            inference.append(delay)
            commands.append(len(response.get("commands", [])))
            if response.get("done"):
                return instance_id, {"turns": turn, "inference_seconds": inference,
                                     "tool_counts": commands}
        raise RuntimeError(f"trace {instance_id} exceeds --max-turns ({max_turns})")

    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as executor:
        return dict(executor.map(read_profile, ids))


def forecast(profile, completed_turns, elapsed, tool_seconds, observed_tools,
             idle_every, idle_seconds, deadline):
    remaining_inference = sum(profile["inference_seconds"][completed_turns:])
    remaining_tools = sum(profile["tool_counts"][completed_turns:])
    next_wait = max(1, completed_turns)
    future_waits = sum(turn % idle_every == 0 for turn in range(next_wait, profile["turns"]))
    measured_tool_mean = tool_seconds / observed_tools if observed_tools else 0.0
    lower_bound = elapsed + remaining_inference
    projected = lower_bound + future_waits * idle_seconds + remaining_tools * measured_tool_mean
    return {"expected_e2e_seconds": projected, "inference_only_e2e_floor_seconds": lower_bound,
            "total_trace_turns": profile["turns"],
            "remaining_turns": profile["turns"] - completed_turns,
            "remaining_inference_seconds": remaining_inference, "remaining_tools": remaining_tools,
            "estimated_tool_seconds": remaining_tools * measured_tool_mean,
            "mean_observed_tool_seconds": measured_tool_mean if observed_tools else None,
            "expected_to_miss": projected > deadline,
            "recoverable": lower_bound <= deadline}


def should_protect(prediction, elapsed, deadline):
    return bool(prediction and prediction["remaining_turns"] > 0 and prediction["expected_to_miss"]
                and prediction["recoverable"] and elapsed < deadline)
