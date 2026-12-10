"""Results replay progress tracking and SLO-aware placement decisions."""
import json
import random
import time
from collections import defaultdict
from pathlib import Path

from results_managed_vmm import write_json
from results_workload_slo import forecast_session
from serve_results_microvm_inference import load_workflow


def phase_profile(manifest, results_root, network_delay_seconds=0.0):
    session, _, turns = load_workflow(manifest)
    terminal = defaultdict(float)
    if session.startswith("terminal-bench/"):
        timing = Path(results_root) / Path(session).with_name("timing.jsonl")
        for line in timing.read_text().splitlines():
            row = json.loads(line)
            if row["kind"] == "tool_seconds":
                terminal[row["turn"]] += row["seconds"]
    counts = defaultdict(int)
    for turn in turns:
        for action in turn["actions"]:
            counts[action["step"]] += 1
    phases = []
    for turn in turns:
        phases.append(("inference", turn["inference_seconds"] + network_delay_seconds))
        if turn["wait_after_inference"]:
            phases.append(("user_wait", 240))
        for action in turn["actions"]:
            step = action["step"]
            duration = action.get("recorded_elapsed_seconds")
            if duration is None:
                duration = (terminal[step] / counts[step] if step in terminal
                            else action["arguments"].get("min_wait_seconds") or 0)
            phases.append(("tool", duration))
            if action["wait_after_action"]:
                phases.append(("user_wait", 240))
    return phases


class Progress:
    def __init__(self, directory, phases, seed):
        self.directory = directory
        rng = random.Random(seed)
        self.phases = [(phase, rng.uniform(180, 300) if phase == "user_wait" else duration)
                       for phase, duration in phases]
        self.offset = self.index = 0
        self.started = None
        self.valid = True
        self.tool_scale = 1.0
        self.tool_actual = self.tool_recorded = 0.0

    def forecast(self, now, elapsed, deadline):
        path = self.directory / "progress.jsonl"
        if path.exists() and self.valid:
            with path.open() as stream:
                stream.seek(self.offset)
                while line := stream.readline():
                    if not line.endswith("\n"):
                        break
                    self.offset = stream.tell()
                    row = json.loads(line)
                    if (self.index >= len(self.phases) or row["index"] != self.index
                            or row["phase"] != self.phases[self.index][0]
                            or (row["event"] == "start") != (self.started is None)):
                        self.valid = False
                        break
                    if row["event"] == "start":
                        self.started = row["monotonic_seconds"]
                        if row["phase"] == "user_wait":
                            self.phases[self.index] = "user_wait", row["scheduled_seconds"]
                    else:
                        phase, duration = self.phases[self.index]
                        if phase == "tool" and duration > 0:
                            self.tool_recorded += duration
                            self.tool_actual += row["elapsed_seconds"]
                            self.tool_scale = self.tool_actual / self.tool_recorded
                        self.index += 1
                        self.started = None
        remaining = {phase: 0.0 for phase in ("inference", "tool", "user_wait")}
        wait_left = None
        for index in range(self.index, len(self.phases)):
            phase, duration = self.phases[index]
            if phase == "tool":
                duration *= self.tool_scale
            if index == self.index and self.started is not None:
                duration = max(0, duration - max(0, now - self.started))
                if phase == "user_wait":
                    wait_left = duration
            remaining[phase] += duration
        forecast = forecast_session(elapsed, deadline,
                                    remaining_inference_seconds=remaining["inference"] if self.valid else None,
                                    remaining_tool_seconds=remaining["tool"] if self.valid else None,
                                    remaining_user_wait_seconds=remaining["user_wait"] if self.valid else None)
        return forecast, wait_left if self.valid else None


def node_bandwidth(path, now):
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 8192))
            lines = stream.read().splitlines(keepends=True)
    except FileNotFoundError:
        return {}
    for line in reversed(lines):
        if not line.endswith(b"\n") or not line.startswith(b"{"):
            continue
        row = json.loads(line)
        if not 0 <= now - row["monotonic_seconds"] <= 5:
            return {}
        return {int(node): rates["read_bytes_per_second"] + rates["write_bytes_per_second"]
                for node, rates in row["nodes"].items()
                if rates["read_bytes_per_second"] is not None and rates["write_bytes_per_second"] is not None}
    return {}


class Placement:
    def __init__(self, args, deadline, record):
        self.args = args
        self.deadline = deadline
        self.record = record
        self.guests = {}
        self.request = None
        self.cooldowns = {}
        self.next_sample = 0
        self.previous_cpu = None

    def add(self, session, target, seed, admitted_at):
        self.guests[session] = (Progress(target, self.args.phase_profiles[session], seed), admitted_at)

    def remove(self, session):
        self.guests.pop(session, None)
        self.cooldowns.pop(session, None)
        if self.request and self.request[0] == session:
            self.request = None

    def state(self, session):
        path = self.guests[session][0].directory / "placement-state.json"
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    def reconcile(self, active):
        for node, guests in active.items():
            for session in list(guests):
                state = self.state(session)
                if state and node != state["memory_node"]:
                    active[state["memory_node"]][session] = guests.pop(session)
        if self.request:
            session, request_id, action = self.request
            state = self.state(session)
            if state and state["ack"] == request_id:
                self.record("placement_result", session=session, action=action, **state)
                self.cooldowns[session] = time.monotonic() + (15 if state["error"] else 5)
                self.request = None

    def send(self, session, action, **placement):
        request_id = time.monotonic_ns()
        path = self.guests[session][0].directory / "placement-request.json"
        write_json(path, {"id": request_id, "action": action, **placement})
        self.request = session, request_id, action
        self.record("placement_request", session=session, action=action, **placement)

    def fast_cpu_util(self):
        ticks = [list(map(int, line.split()[1:9])) for line in Path("/proc/stat").read_text().splitlines()
                 if line.split()[0] in self.args.fast_cpu_labels]
        total, idle = sum(map(sum, ticks)), sum(row[3] + row[4] for row in ticks)
        previous, self.previous_cpu = self.previous_cpu, (total, idle)
        if previous is None or total <= previous[0]:
            return None
        return 1 - (idle - previous[1]) / (total - previous[0])

    def tick(self, now, room, host_room, pending, reservation):
        if self.request or now < self.next_sample:
            return
        self.next_sample = now + 1
        bandwidth = node_bandwidth(self.args.bandwidth_log, now)
        fast_cpu = self.fast_cpu_util()
        candidates = []
        for session, (progress, admitted_at) in self.guests.items():
            state = self.state(session)
            forecast, wait_left = progress.forecast(now, now - admitted_at, self.deadline)
            self.record("placement_forecast", session=session, wait_remaining_seconds=wait_left,
                        bandwidth_proxy_bytes_per_second=(bandwidth.get(state["memory_node"])
                                                          if state and not state["spilled"] else None), **forecast)
            if state and now >= self.cooldowns.get(session, 0):
                candidates.append((session, state, forecast, wait_left))
        for session, state, forecast, wait_left in candidates:
            if state["spilled"] and host_room >= reservation:
                node = next((node for node in (1, 0) if room[node] >= reservation), None)
                if node is not None and (not pending or wait_left is None or wait_left <= 45):
                    self.send(session, "restore", cpu_node=node, memory_node=node)
                    return

        at_risk = sorted((row for row in candidates if not row[1]["spilled"] and row[1]["memory_node"] == 1
                          and row[2]["predicted_miss"] and not row[2]["deadline_crossed"]
                          and row[2]["remaining_tool_seconds"] > 0),
                         key=lambda row: row[2]["projected_slack_seconds"])
        for session, state, _, _ in at_risk:
            rate = bandwidth.get(state["memory_node"])
            if (state["cpu_node"] == 1 and rate is not None and rate <= self.args.bandwidth_limit_bytes
                    and fast_cpu is not None and fast_cpu < 0.9):
                self.send(session, "move", cpu_node=0, memory_node=1)
                return
            if room[0] >= reservation:
                self.send(session, "move", cpu_node=0, memory_node=0)
                return

        if (pending or at_risk) and room[0] < reservation <= room[1]:
            for session, state, forecast, wait_left in candidates:
                slack = forecast["projected_slack_seconds"]
                if (not state["spilled"] and state["memory_node"] == 0 and wait_left is not None
                        and wait_left >= 30 and slack is not None and slack >= 30):
                    self.send(session, "move", cpu_node=1, memory_node=1)
                    return

        if not pending or (host_room >= reservation and max(room.values()) >= reservation):
            return
        for session, state, forecast, wait_left in candidates:
            slack = forecast["projected_slack_seconds"]
            releases = [other_forecast["projected_completion_seconds"] - other_forecast["elapsed_seconds"]
                        for other, other_state, other_forecast, _ in candidates
                        if other != session and not other_state["spilled"]
                        and other_forecast["projected_completion_seconds"] is not None]
            if (not state["spilled"] and state["memory_node"] == 1 and not state["error"]
                    and wait_left is not None and wait_left >= 90 and slack is not None
                    and releases and slack >= 90 + max(0, min(releases) - wait_left)):
                self.send(session, "spill")
                return
