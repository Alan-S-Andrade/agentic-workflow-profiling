"""Execute successive shell actions in one persistent container."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

config = json.loads(Path("/results-replay/fetch-manifest.json").read_text())
images = config["images"]
if len(images) != 1:
    raise RuntimeError("shell container setup requires exactly one recorded image")
image = images[0]["repo_digests"][0] if images[0]["repo_digests"] else images[0]["reference"]
environment = config["inputs"]["recorded_environment"]
run_args = environment.get("run_args", [])
network = "none" if "--network=none" in run_args else "host"
container_args = ["docker", "run", "-d", "--network", network,
                  "--workdir", environment.get("cwd", "/testbed")]
for key, value in environment.get("env", {}).items():
    container_args += ["--env", f"{key}={value}"]
container_args += ["--entrypoint", "/bin/sh", image,
                   "-c", "while :; do sleep 3600; done"]
container = subprocess.check_output(
    container_args, text=True).strip()
try:
    for line in sys.stdin:
        event = json.loads(line)
        if event["name"] != "bash":
            raise RuntimeError(f"unsupported container tool: {event['name']}")
        command = event["arguments"]["command"]
        began = time.process_time()
        exec_args = ["docker", "exec"]
        if os.environ.get("RESULTS_REPLAY_PROCESS_PROFILE") == "1":
            exec_args += ["-e", "PYTEST_ADDOPTS=--durations=0 -vv"]
        result = subprocess.run(exec_args + [container, "/bin/bash", "-c", command],
                                capture_output=True, text=True, errors="replace")
        print(json.dumps({"returncode": result.returncode,
                          "output": result.stdout + result.stderr,
                          "cpu_seconds": max(0, time.process_time() - began)}), flush=True)
finally:
    subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL)
