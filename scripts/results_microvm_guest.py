"""Replay a baked manifest inside a Cloud Hypervisor guest."""
import json
import math
import os
import random
import resource
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path("/results-replay")
HTTP = build_opener(ProxyHandler({}))


def connect_inference():
    config = dict(word.split("=", 1) for word in Path("/proc/cmdline").read_text().split()
                  if word.startswith("results_replay_") and "=" in word)
    interface, = sorted(path.name for path in Path("/sys/class/net").iterdir() if path.name != "lo")
    ip = [str(ROOT / "busybox"), "ip"]
    subprocess.run([*ip, "addr", "add", config["results_replay_ip"], "dev", interface], check=True)
    subprocess.run([*ip, "link", "set", interface, "up"], check=True)
    return config


def request_turn(endpoint, manifest, turn):
    body = json.dumps({"instance_id": manifest["session"], "trace_id": manifest["trace_id"],
                       "turn": turn}).encode()
    request = Request(endpoint, body, {"Content-Type": "application/json"})
    with HTTP.open(request, timeout=930) as response:
        reply = json.load(response)
    if reply["turn"] != turn:
        raise RuntimeError(f"inference server returned the wrong turn for request {turn}")
    return reply


def cpu_seconds():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def bash_tool(event, cwd, env):
    before = cpu_seconds()
    result = subprocess.run(["/bin/bash", "-c", event["arguments"]["command"]], cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    return {"returncode": result.returncode, "output": result.stdout,
            "cpu_seconds": cpu_seconds() - before}


def adapter_tool(adapter, event):
    adapter.stdin.write(json.dumps(event) + "\n")
    adapter.stdin.flush()
    line = adapter.stdout.readline()
    if not line:
        raise RuntimeError("tool adapter closed its output")
    result = json.loads(line)
    seconds = result["cpu_seconds"]
    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("tool adapter must report measured, nonnegative CPU seconds")
    return result


def replay(manifest, config):
    runtime = manifest["runtime"]
    cwd = runtime.get("workdir", "/")
    env = {**os.environ, **runtime.get("env", {})}
    endpoint = config["results_replay_endpoint"]
    profile = config.get("results_replay_profile") == "1"
    user_wait = config.get("results_replay_user_wait") == "1"
    live_progress = config.get("results_replay_live_progress") == "1"
    phase_index = -1
    rng = random.Random(int(config.get("results_replay_seed", "0")))
    marker = (ROOT / "tool-boundaries.csv"
              if config.get("results_replay_process_profile") == "1" else None)
    start = time.monotonic()
    adapter = None

    def emit(event, phase, turn, **data):
        body = json.dumps({"event": event, "phase": phase, "index": phase_index,
                           "turn": turn, **data}).encode()
        request = Request(endpoint.removesuffix("/inference") + "/progress", body,
                          {"Content-Type": "application/json"})
        with HTTP.open(request, timeout=5) as reply:
            reply.read()

    @contextmanager
    def phase(phase_name, turn, **data):
        nonlocal phase_index
        if not live_progress:
            yield
            return
        phase_index += 1
        emit("start", phase_name, turn, **data)
        began = time.monotonic()
        try:
            yield
        finally:
            emit("finish", phase_name, turn, elapsed_seconds=time.monotonic() - began)

    def wait_for_user(timings, turn):
        delay = rng.uniform(180, 300)
        timings.write(json.dumps({"kind": "user_wait", "turn": turn, "seconds": delay}) + "\n")
        os.sync()
        with phase("user_wait", turn, scheduled_seconds=delay):
            time.sleep(delay)

    try:
        if runtime.get("adapter"):
            adapter = subprocess.Popen(
                runtime["adapter"], cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
        with (ROOT / "timings.jsonl").open("w", buffering=1) as timings:
            turn = 1
            action_number = 0
            seen_agent = False
            while True:
                began = time.monotonic()
                with phase("inference", turn):
                    reply = request_turn(endpoint, manifest, turn)
                timings.write(json.dumps({
                    "kind": "inference", "step": reply["step"], "turn": turn, "phase": reply["phase"],
                    "recorded_inference_seconds": reply["inference_seconds"],
                    "elapsed_seconds": time.monotonic() - began,
                }) + "\n")
                if live_progress and user_wait and reply["wait_after_inference"]:
                    wait_for_user(timings, turn)
                for event in reply["actions"]:
                    action_number += 1
                    if marker:
                        with marker.open("a") as boundaries:
                            boundaries.write(f"{action_number},start,{time.monotonic_ns()}\n")
                    began = time.monotonic()
                    try:
                        with phase("tool", turn):
                            result = adapter_tool(adapter, event) if adapter else bash_tool(event, cwd, env)
                    finally:
                        if marker:
                            with marker.open("a") as boundaries:
                                boundaries.write(f"{action_number},end,{time.monotonic_ns()}\n")
                    timings.write(json.dumps({
                        **result, "step": event["step"], "kind": "tool", "turn": turn,
                        "elapsed_seconds": time.monotonic() - began,
                    }) + "\n")
                    if live_progress and user_wait and event["wait_after_action"]:
                        wait_for_user(timings, turn)
                seen_agent |= reply["phase"] == "agent"
                if reply.get("done") or (profile and seen_agent):
                    os.sync()
                    break
                if user_wait and not live_progress and seen_agent and reply.get("next_phase") == "agent":
                    wait_for_user(timings, turn)
                turn += 1
        if adapter:
            adapter.stdin.close()
            if adapter.wait(timeout=30):
                raise RuntimeError("tool adapter exited unsuccessfully")
        return {"status": "completed", "end_to_end_seconds": time.monotonic() - start,
                "first_turn_profile": profile}
    finally:
        if adapter and adapter.poll() is None:
            adapter.kill()
            adapter.wait()


def main():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    try:
        summary = replay(manifest, connect_inference())
    except Exception as exc:
        summary = {"status": "failed", "error": str(exc)}
    summary["session"] = manifest["session"]
    (ROOT / "summary.json").write_text(json.dumps(summary) + "\n")
    os.sync()


if __name__ == "__main__":
    main()
