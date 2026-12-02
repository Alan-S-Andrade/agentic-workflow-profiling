#!/usr/local/bin/python3
"""Replay MCP actions against seeded services inside the guest."""
import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path("/opt/results-enterprise")
HTTP = build_opener(ProxyHandler({}))


def stop(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def start(service):
    command = service["command"]
    environment = {**os.environ, **service["env"]}
    if service["root"] != "/":
        return subprocess.Popen(
            ["/results-replay/busybox", "chroot", service["root"], "/bin/sh",
             "-c", 'cd "$1" && shift && exec "$@"', "sh", service["cwd"], *command],
            env=environment, stdout=sys.stderr,
        )
    return subprocess.Popen(command, cwd=service["cwd"], env=environment, stdout=sys.stderr)


def wait_ready(process, endpoint):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("EnterpriseOps service exited during startup")
        try:
            with HTTP.open(endpoint + "/openapi.json", timeout=1):
                return
        except OSError:
            time.sleep(.25)
    raise TimeoutError("EnterpriseOps service failed to become ready")


def call(service, action):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": action["name"], "arguments": action["arguments"]}}
    req = Request(service["endpoint"] + "/mcp", json.dumps(payload).encode(), {
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        **service["headers"],
    })
    with HTTP.open(req, timeout=90) as response:
        body = response.read().decode()
        if response.headers.get_content_type() == "text/event-stream":
            body = next(line[6:] for line in body.splitlines() if line.startswith("data: "))
        return json.loads(body)


def service_cpu(process):
    total = 0
    for path in Path(f"/proc/{process.pid}/task").glob("*/schedstat"):
        try:
            total += int(path.read_text().split()[0])
        except (FileNotFoundError, ProcessLookupError):
            pass
    return total / 1e9


def configure_loopback(service):
    subprocess.run(["/results-replay/busybox", "ip", "link", "set", "lo", "up"], check=True)
    for root in {"/", service["root"]}:
        (Path(root) / "etc/hosts").write_text("127.0.0.1 localhost\n::1 localhost ip6-localhost\n")


def run_service(service):
    configure_loopback(service)
    port = "8003" if service["name"] == "gym-calendar" else "8005"
    service["command"][service["command"].index("--port") + 1] = port
    service["endpoint"] = f"http://127.0.0.1:{port}"
    process = start(service)
    try:
        wait_ready(process, service["endpoint"])
        print(json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            action = json.loads(line)
            before = time.process_time() + service_cpu(process)
            output = call(service, action)
            reply = {"cpu_seconds": max(0, time.process_time() + service_cpu(process) - before),
                     "output": output}
            if "error" in output:
                reply["error"] = output["error"]
            print(json.dumps(reply), flush=True)
    finally:
        stop(process)


def receive(worker):
    line = worker.stdout.readline()
    if not line:
        raise RuntimeError("EnterpriseOps worker closed its output")
    return json.loads(line)


def close_worker(worker):
    if worker.stdin:
        worker.stdin.close()
    try:
        worker.wait(timeout=15)
    except subprocess.TimeoutExpired:
        stop(worker)


def main():
    config = json.loads((ROOT / "service.json").read_text())
    if len(sys.argv) > 1:
        name = sys.argv[1]
        run_service({**config["services"][name], "name": name})
        return
    with ExitStack() as cleanup:
        workers = {}
        for name in config["services"]:
            command = [sys.executable, __file__, name]
            if len(config["services"]) > 1:
                command = ["/results-replay/busybox", "unshare", "-n", *command]
            worker = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            cleanup.callback(close_worker, worker)
            workers[name] = worker
        for worker in workers.values():
            if receive(worker).get("ready") is not True:
                raise RuntimeError("EnterpriseOps worker did not report readiness")
        if os.environ.get("RESULTS_TOOL_CGROUP"):
            print(json.dumps({"ready": True}), flush=True)
        for line, route in zip(iter(sys.stdin.readline, ""), iter(config["actions"])):
            action = json.loads(line)
            if action["name"] != route["name"]:
                raise ValueError("EnterpriseOps replay action differs from the recorded routing")
            worker = workers[route["service"]]
            worker.stdin.write(line)
            worker.stdin.flush()
            print(json.dumps(receive(worker)), flush=True)


if __name__ == "__main__":
    main()
