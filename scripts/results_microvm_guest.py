"""Replay a baked manifest inside a Cloud Hypervisor guest."""
import json
import fcntl
import math
import os
import pwd
import random
import resource
import subprocess
import sys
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


def replay(manifest, config, *, sync=os.sync, hold=None, before_hold=None):
    runtime = manifest["runtime"]
    cwd = runtime.get("workdir", "/")
    # Docker supplies HOME from the selected user even when Config.Env omits
    # it. A bare VM init does not; FreeCAD's Python initialization crashes
    # without it. Explicit recorded environment settings take precedence.
    env = {**os.environ, 'HOME': pwd.getpwuid(os.getuid()).pw_dir, **runtime.get("env", {})}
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
    page_snapshots = config.get('results_replay_page_snapshots') == '1'

    def capture(label):
        if page_snapshots:
            subprocess.run([sys.executable, str(ROOT / 'page-snapshot.py'), endpoint, label], check=True)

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
        sync()
        with phase("user_wait", turn, scheduled_seconds=delay):
            time.sleep(delay)

    try:
        if runtime.get("adapter"):
            adapter = subprocess.Popen(
                runtime["adapter"], cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
        capture('ready')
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
                if turn == 1 or turn % 10 == 0:
                    capture(f'turn-{turn}')
                if reply.get("done") or (profile and seen_agent):
                    capture('finished')
                    sync()
                    break
                if user_wait and not live_progress and seen_agent and reply.get("next_phase") == "agent":
                    wait_for_user(timings, turn)
                turn += 1
        replay_finished = time.monotonic()
        if before_hold is not None:
            before_hold()
            sync()
        if hold is not None:
            hold()
        if adapter:
            adapter.stdin.close()
            if adapter.wait(timeout=30):
                raise RuntimeError("tool adapter exited unsuccessfully")
        return {"status": "completed", "end_to_end_seconds": time.monotonic() - start,
                "active_replay_seconds": replay_finished - start,
                "resident_hold_seconds": time.monotonic() - replay_finished,
                "first_turn_profile": profile}
    finally:
        if adapter and adapter.poll() is None:
            adapter.kill()
            adapter.wait()


def main():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    observers = []
    def stop_observers():
        failures=[]
        for process in reversed(observers):
            if process.poll() is None:
                process.terminate()
            try:
                if process.wait(timeout=120):failures.append(process.pid)
            except subprocess.TimeoutExpired:
                process.kill();process.wait();failures.append(process.pid)
        observers.clear()
        if failures:raise RuntimeError(f'guest runtime observer failed: {failures}; see observation stderr')
    try:
        config = connect_inference()
        if config.get('results_replay_tool_observation') == '1':
            log = (ROOT/'observation-stderr.log').open('w')
            tracer = subprocess.Popen([sys.executable,str(ROOT/'process-trace.py')],
                                      env={**os.environ,'RESULTS_EXEC_ONLY':'1'},stdout=log,stderr=log)
            observers.append(tracer)
            deadline=time.monotonic()+30
            while not (ROOT/'process-profile-ready.json').exists():
                if tracer.poll() is not None or time.monotonic()>deadline:
                    raise RuntimeError('exec observer failed to become ready')
                time.sleep(.1)
            ready=json.loads((ROOT/'process-profile-ready.json').read_text())
            if ready['status']!='ready':raise RuntimeError(str(ready))
            observers.append(subprocess.Popen([sys.executable,str(ROOT/'runtime-observer.py'),
                                                config['results_replay_endpoint']],stdout=log,stderr=log))
        def hold():
            frozen = config.get('results_replay_freeze_root') == '1'
            descriptor=os.open('/',os.O_RDONLY|os.O_DIRECTORY) if frozen else None
            if frozen:fcntl.ioctl(descriptor,0xC0045877,0)  # FIFREEZE
            request = Request(config['results_replay_endpoint'].removesuffix('/inference') + '/resident',
                              json.dumps({'filesystem_frozen':frozen}).encode(), {'Content-Type': 'application/json'})
            try:
                with HTTP.open(request, timeout=86400) as reply:
                    reply.read()
            finally:
                if frozen:
                    fcntl.ioctl(descriptor,0xC0045878,0)  # FITHAW
                    os.close(descriptor)
        summary = replay(manifest, config, hold=hold if config.get('results_replay_retain') == '1' else None,
                         before_hold=stop_observers if observers else None)
    except Exception as exc:
        summary = {"status": "failed", "error": str(exc)}
    finally:
        if observers:
            try:stop_observers()
            except Exception:pass
    summary["session"] = manifest["session"]
    (ROOT / "summary.json").write_text(json.dumps(summary) + "\n")
    os.sync()


if __name__ == "__main__":
    main()
