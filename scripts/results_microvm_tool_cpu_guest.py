"""Execute only recorded tool actions and measure their guest cgroup CPU use."""
import json
import os
import select
import subprocess
import time
from pathlib import Path

ROOT = Path("/results-replay")
CGROUP_ROOT = Path("/sys/fs/cgroup")
TOOLS = CGROUP_ROOT / "results-tools"


def tool_cpu_us():
    if any(path.is_dir() and path != TOOLS for path in CGROUP_ROOT.iterdir()):
        raise RuntimeError("tool services must stay in the results-tools cgroup or its descendants")
    return int(dict(line.split() for line in (TOOLS / "cpu.stat").read_text().splitlines())["usage_usec"])


def join_tool_group():
    (TOOLS / "cgroup.procs").write_text(str(os.getpid()))


def adapter_reply(adapter):
    if not select.select([adapter.stdout], [], [], 300)[0]:
        raise TimeoutError("tool adapter did not respond within 300 seconds")
    line = adapter.stdout.readline()
    if not line:
        raise RuntimeError("tool adapter closed its output")
    reply = json.loads(line)
    if not isinstance(reply, dict):
        raise RuntimeError("tool adapter reply must be a JSON object")
    return reply


def replay(plan, runtime):
    TOOLS.mkdir()
    env = {**os.environ, **runtime.get("env", {}), "RESULTS_TOOL_CGROUP": str(TOOLS)}
    cwd = runtime.get("workdir", "/")
    command = runtime.get("adapter")
    if (ROOT / "tool-cpu-adapter.py").is_file():
        original = Path(command[0]).parent if command else Path(cwd)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(original), cwd, env.get("PYTHONPATH")]))
        command = [runtime.get("python", "/usr/bin/python3"), str(ROOT / "tool-cpu-adapter.py")]
    adapter = None
    actions = plan["actions"]
    try:
        if actions and command:
            adapter = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                text=True, preexec_fn=join_tool_group,
            )
            if adapter_reply(adapter).get("ready") is not True:
                raise RuntimeError("tool adapter must send {\"ready\": true} after setup")
        with (ROOT / "tool-cpu.jsonl").open("w", buffering=1) as log:
            for action in actions:
                before = tool_cpu_us()
                started = time.monotonic()
                if adapter:
                    adapter.stdin.write(json.dumps(action) + "\n")
                    adapter.stdin.flush()
                    outcome = adapter_reply(adapter)
                    if outcome.get("ready") is not None:
                        raise RuntimeError("unexpected adapter readiness message during a tool call")
                else:
                    if action["name"] != "bash":
                        raise RuntimeError(f"{action['name']} requires a tool adapter")
                    completed = subprocess.run(
                        ["/bin/bash", "-c", action["arguments"]["command"]],
                        cwd=cwd, env=env, preexec_fn=join_tool_group,
                    )
                    outcome = {"returncode": completed.returncode}
                used = tool_cpu_us() - before
                log.write(json.dumps({
                    "action": action["action"], "step": action["step"], "name": action["name"],
                    "cpu_usec": used, "cpu_seconds": used / 1e6,
                    "elapsed_seconds": time.monotonic() - started,
                    "returncode": outcome.get("returncode"), "error": outcome.get("error"),
                }) + "\n")
        if adapter:
            adapter.stdin.close()
            if adapter.wait(timeout=30):
                raise RuntimeError("tool adapter exited unsuccessfully")
    finally:
        if adapter and adapter.poll() is None:
            adapter.kill()
            adapter.wait()


def main():
    plan = json.loads((ROOT / "tool-cpu-plan.json").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    result = {"session": plan["session"], "trace_id": plan["trace_id"]}
    try:
        if (plan["session"], plan["trace_id"]) != (manifest["session"], manifest["trace_id"]):
            raise RuntimeError("tool plan does not match the prepared disk")
        replay(plan, manifest["runtime"])
        result["status"] = "completed"
    except Exception as exc:
        result.update(status="failed", error=str(exc))
    (ROOT / "tool-cpu-summary.json").write_text(json.dumps(result) + "\n")
    os.sync()


if __name__ == "__main__":
    main()
