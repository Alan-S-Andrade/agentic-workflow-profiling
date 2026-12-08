"""Configure networking, run session setup, and start inference replay."""
import json
import importlib.util
from pathlib import Path
import subprocess
import traceback

ROOT = Path("/results-replay")
spec = importlib.util.spec_from_file_location("results_microvm_guest", ROOT / "guest.py")
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)

def main():
    manifest = json.loads((ROOT / "manifest.json").read_text())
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
        summary = guest.replay(manifest, config)
    except Exception as exc:
        summary = {"status": "failed", "error": str(exc), "traceback": traceback.format_exc()}
    summary["session"] = manifest["session"]
    (ROOT / "summary.json").write_text(json.dumps(summary) + "\n")

if __name__ == "__main__":
    main()
