#!/usr/bin/env python3
"""Run one workload with local inference and NUMA bandwidth collection."""
import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from serve_results_microvm_inference import InferenceServer

SCRIPTS = Path(__file__).resolve().parent
TRACES = SCRIPTS.parent / "traces"
WORKLOADS = {
    "DABstep": (12288, "results-replay-disks-fetched-dabstep"),
    "tau2-bench": (12288, "results-replay-disks-fetched-tau2"),
    "mini-swe-agent": (12288, "results-replay-disks-fetched-mini"),
    "harvey-labs": (16384, None),
    "terminal-bench": (32768, None),
}
NETWORK_DELAY_SECONDS = 0.025


def wait_for_bandwidth(path, collector):
    deadline = time.monotonic() + 15
    while not path.stat().st_size:
        if collector.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError(f"bandwidth collector did not start. See {path.with_suffix('.log')}")
        time.sleep(0.1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=WORKLOADS)
    parser.add_argument("--output", type=Path, help="fresh run directory (default: unique directory in /var/tmp)")
    parser.add_argument("--duration-seconds", type=float, help="override the workload window")
    args = parser.parse_args()
    catalog = TRACES / "results-inference-catalog"
    inventory = json.loads((catalog / "inventory.json").read_text())
    manifests = [catalog / row["manifest"] for row in inventory if row["workload"] == args.workload]
    memory, disk_catalog = WORKLOADS[args.workload]
    if disk_catalog:
        inputs = ["--catalog", str(TRACES / disk_catalog)]
    else:
        prep = TRACES / "results-environment-preparation"
        inputs = ["--shared-boot", str(prep / "shared-boot/disk-py312.ext4"),
                  "--fetch-setup", str(prep / "fetch-setup")]
    if args.output:
        output = args.output.resolve()
        output.mkdir(parents=True)
    else:
        output = Path(tempfile.mkdtemp(prefix=f"{args.workload}-dynamic.", dir="/var/tmp"))
    print(f"Run directory: {output}", flush=True)
    env = dict(os.environ)
    env.setdefault("MICROVM_KERNEL", "/var/lib/results-microvm/vmlinuz-5.15.0-204-generic")
    env.setdefault("MICROVM_INITRAMFS", "/boot/initrd.img-5.15.0-204-generic")

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    bandwidth = output / "bandwidth.jsonl"
    with InferenceServer(("127.0.0.1", 0), manifests, NETWORK_DELAY_SECONDS) as server, \
            bandwidth.open("x") as samples, bandwidth.with_suffix(".log").open("x") as log:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        collector = None
        try:
            collector = subprocess.Popen(["sudo", "-n", sys.executable, "-B", str(SCRIPTS / "numa_dram_bandwidth.py")],
                                         stdout=samples, stderr=log, start_new_session=True)
            wait_for_bandwidth(bandwidth, collector)
            command = [sys.executable, "-B", str(SCRIPTS / "results_numa_pressure_experiment.py"), *inputs,
                       "--workload", args.workload, "--trace-catalog", str(catalog),
                       "--inference-endpoint", f"http://127.0.0.1:{server.server_port}/v1/inference",
                       "--output", str(output / "results"), "--memory-mib", str(memory), "--seed", "42",
                       "--dynamic-placement", "--bandwidth-log", str(bandwidth), "--prefault",
                       "--cold-start", "--discard-private-disks"]
            if args.duration_seconds is not None:
                command += ["--duration-seconds", str(args.duration_seconds)]
            with subprocess.Popen(command, env=env, start_new_session=True) as trial:
                try:
                    return trial.wait()
                except KeyboardInterrupt:
                    trial.terminate()
                    trial.wait()
                    return 130
        finally:
            try:
                if collector is not None and collector.poll() is None:
                    subprocess.run(["sudo", "-n", "kill", "-TERM", str(collector.pid)], check=False)
                    collector.wait(timeout=10)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
