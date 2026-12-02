"""Replay recorded tool actions and mark whole tool-step intervals for host TMA."""
import json
import os
import runpy
import select
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/results-replay")
CGROUP_ROOT = Path("/sys/fs/cgroup")
TOOLS = CGROUP_ROOT / "results-tools"
LEGACY_STREAM_IMAGES = {
    "results-replay/dabstep:smoke",
    "results-replay/enterprise:smoke",
    "results-replay/cargo-flight-dispatch-adapter:smoke",
}
LEGACY_TOOL_GROUPS = {
    "results-replay/enterprise:smoke": "service",
    "results-replay/cargo-flight-dispatch-adapter:smoke": "terminal",
}


def tool_cpu_us(groups):
    if any(path.is_dir() and path not in groups for path in CGROUP_ROOT.iterdir()):
        raise RuntimeError("tool services must stay in the results-tools cgroup or its descendants")
    return sum(int(dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())["usage_usec"])
               for group in groups if group.is_dir())


def join_tool_group():
    (TOOLS / "cgroup.procs").write_text(str(os.getpid()))


def mark_topdown(kind, step):
    print(f"__RESULTS_TOOL_TMA__{kind} {step}", flush=True)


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


def legacy_stream_adapter(plan, runtime, command):
    if not command or not (
        plan["session"].startswith(("tau2-bench/", "harvey-labs/"))
        or runtime.get("image") in LEGACY_STREAM_IMAGES
    ):
        return False
    source = Path(command[0]).read_text()
    return ("for line in sys.stdin:" in source
            and '"ready"' not in source and "'ready'" not in source)


def replay(plan, runtime):
    TOOLS.mkdir()
    groups = {TOOLS}
    env = {**os.environ, **runtime.get("env", {}), "RESULTS_TOOL_CGROUP": str(TOOLS)}
    cwd = runtime.get("workdir", "/")
    command = runtime.get("adapter")
    if (ROOT / "tool-cpu-adapter.py").is_file():
        original = Path(command[0]).parent if command else Path(cwd)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(original), cwd, env.get("PYTHONPATH")]))
        command = [runtime.get("python", "/usr/bin/python3"), str(ROOT / "tool-cpu-adapter.py")]
    elif legacy_stream_adapter(plan, runtime, command):
        command = [runtime.get("python", "/usr/bin/python3"), __file__, "--stream-adapter", *command]
        if runtime.get("image") in LEGACY_TOOL_GROUPS:
            groups.add(CGROUP_ROOT / LEGACY_TOOL_GROUPS[runtime["image"]])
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
        active_step = None
        try:
            with (ROOT / "tool-cpu.jsonl").open("w", buffering=1) as log:
                for action in actions:
                    if action["step"] != active_step:
                        if active_step is not None:
                            mark_topdown("END", active_step)
                        active_step = action["step"]
                        mark_topdown("START", active_step)
                    before = tool_cpu_us(groups)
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
                    used = tool_cpu_us(groups) - before
                    log.write(json.dumps({
                        "action": action["action"], "step": action["step"], "name": action["name"],
                        "cpu_usec": used, "cpu_seconds": used / 1e6,
                        "elapsed_seconds": time.monotonic() - started,
                        "returncode": outcome.get("returncode"), "error": outcome.get("error"),
                    }) + "\n")
        finally:
            if active_step is not None:
                mark_topdown("END", active_step)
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


def run_stream_adapter(path, arguments):
    # These bundled adapters read stdin after initializing their replay state.
    def ready_input(stream):
        print(json.dumps({"ready": True}), flush=True)
        yield from stream

    sys.stdin = ready_input(sys.stdin)
    sys.path.insert(0, str(Path(path).parent))
    sys.argv = [path, *arguments]
    if path == "/usr/local/bin/replay-terminal":
        # The legacy terminal mount fails when the profiling init has mounted cgroup2.
        source = Path(path).read_text().replace(
            "subprocess.run(['mount', '-t', 'cgroup2', 'none', str(cgroup_root)], check=True)",
            "assert (cgroup_root / 'cgroup.controllers').is_file()",
        )
        exec(compile(source, path, "exec"), {"__name__": "__main__", "__file__": path})
    else:
        runpy.run_path(path, run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--stream-adapter"]:
        run_stream_adapter(sys.argv[2], sys.argv[3:])
    else:
        main()
