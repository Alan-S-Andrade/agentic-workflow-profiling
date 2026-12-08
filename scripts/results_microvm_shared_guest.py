"""Configure networking, run session setup, and start inference replay."""
import json
import importlib.util
import os
from pathlib import Path
import subprocess
import time
import traceback

ROOT = Path("/results-replay")
spec = importlib.util.spec_from_file_location("results_microvm_guest", ROOT / "guest.py")
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)

def main():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    config = {}
    tracer = None
    trace_log = None
    try:
        config = guest.connect_inference()
        subprocess.run(["/results-replay/busybox", "ip", "route", "add", "default", "via",
                        config["results_replay_gateway"]], check=True)
        Path("/etc/resolv.conf").unlink(missing_ok=True)
        Path("/etc/resolv.conf").write_text("nameserver 8.8.8.8\nnameserver 8.8.4.4\n")
        with (ROOT / "setup.log").open("w", buffering=1) as log:
            result = subprocess.Popen(["/bin/sh", str(ROOT / "setup.sh")],
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True)
            for line in result.stdout:
                log.write(line)
                print(line, end="", flush=True)
            if result.wait(timeout=900):
                raise RuntimeError(f"session setup exited {result.returncode}; see setup.log")
        if config.get("results_replay_process_profile") == "1":
            os.environ["RESULTS_REPLAY_PROCESS_PROFILE"] = "1"
            (ROOT / "tool-boundaries.csv").unlink(missing_ok=True)
            ready = ROOT / "process-profile-ready.json"
            ready.unlink(missing_ok=True)
            trace_log = (ROOT / "process-trace-stderr.log").open("w")
            tracer = subprocess.Popen(["/usr/bin/env", "python3",
                                       str(ROOT / "process-trace.py")],
                                      stdout=trace_log, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 15
            while not ready.exists() and tracer.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            status = json.loads(ready.read_text()) if ready.exists() else {}
            if status.get("status") != "ready":
                raise RuntimeError(f"process tracer did not start: {status}")
        summary = guest.replay(manifest, config)
    except Exception as exc:
        summary = {"status": "failed", "error": str(exc), "traceback": traceback.format_exc()}
    finally:
        if tracer and tracer.poll() is None:
            tracer.terminate()
            try:
                tracer.wait(timeout=60)
            except subprocess.TimeoutExpired:
                tracer.kill()
                tracer.wait()
        if trace_log:
            trace_log.close()
    if config.get("results_replay_process_profile") == "1":
        profile = ROOT / "process-profile.json"
        summary["process_profile_status"] = (
            json.loads(profile.read_text()).get("status") if profile.exists() else "missing")
    summary["session"] = manifest["session"]
    (ROOT / "summary.json").write_text(json.dumps(summary) + "\n")

if __name__ == "__main__":
    main()
