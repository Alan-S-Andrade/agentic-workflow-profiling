#!/usr/bin/env python3
"""Sample 50 configured sessions and replay them with the shared microVM image."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import random
import secrets
import subprocess
import threading


ROOT = Path(__file__).resolve().parent
WORKLOADS = {"DABstep", "harvey-labs", "mini-swe-agent", "tau2-bench", "terminal-bench"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=50, help="number of distinct sessions (default: 50)")
    parser.add_argument("--seed", type=int, help="repeat a selection; omitted uses a fresh random seed")
    parser.add_argument("--selection-output", type=Path,
                        default=ROOT / "replay-random-50-selection.json")
    parser.add_argument("--report", type=Path, default=ROOT / "replay-random-50-report.json")
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "replay-random-50-runs")
    parser.add_argument("--inference-endpoint",
                        help="use an existing /v1/inference endpoint instead of starting one locally")
    parser.add_argument("--dry-run", action="store_true", help="save and print the selection without booting VMs")
    args = parser.parse_args()

    inventory = json.loads((ROOT / "results-inference-catalog/inventory.json").read_text())
    candidates = []
    for row in inventory:
        if row["workload"] not in WORKLOADS:
            continue
        manifest_path = ROOT / "results-inference-catalog" / row["manifest"]
        manifest = json.loads(manifest_path.read_text())
        candidates.append({**row, "trace_id": manifest["trace_id"]})
    if len(candidates) != 198 or len({row["session"] for row in candidates}) != 198:
        parser.error(f"expected 198 distinct configured sessions, found {len(candidates)}")
    missing = [row["session"] for row in candidates
               if not (ROOT / "results-environment-preparation/fetch-setup" / row["workload"]
                       / row["trace_id"] / "setup.sh").is_file()
               or not (ROOT / "results-environment-preparation/fetch-setup" / row["workload"]
                       / row["trace_id"] / "fetch-manifest.json").is_file()]
    if missing:
        parser.error(f"{len(missing)} sessions lack generated fetch/setup files; first: {missing[0]}")
    if not 1 <= args.count <= len(candidates):
        parser.error(f"--count must be between 1 and {len(candidates)}")

    seed = args.seed if args.seed is not None else secrets.randbits(64)
    chosen = set(row["session"] for row in random.Random(seed).sample(candidates, args.count))
    selected = [{"session": row["session"], "workload": row["workload"],
                 "trace_id": row["trace_id"]}
                for row in candidates if row["session"] in chosen]
    args.selection_output.parent.mkdir(parents=True, exist_ok=True)
    args.selection_output.write_text(json.dumps({
        "seed": seed, "pool_size": len(candidates), "sample_size": len(selected),
        "sessions": selected,
    }, indent=2) + "\n")
    print(f"Selected {len(selected)} of {len(candidates)} sessions (seed {seed}).", flush=True)
    print(f"Selection: {args.selection_output.resolve()}", flush=True)
    for row in selected:
        print(row["session"], flush=True)
    if args.dry_run:
        return 0

    environment = os.environ.copy()
    environment["MICROVM_REPLAY_REPORT"] = str(args.report.resolve())
    environment["MICROVM_REPLAY_RUNS_DIR"] = str(args.runs_dir.resolve())
    server = None
    thread = None
    if args.inference_endpoint:
        environment["RESULTS_INFERENCE_ENDPOINT"] = args.inference_endpoint
    else:
        module_path = ROOT.parent / "scripts/serve_results_microvm_inference.py"
        spec = importlib.util.spec_from_file_location("serve_results_microvm_inference", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        manifests = [ROOT / "results-inference-catalog" / row["manifest"]
                     for row in candidates if row["session"] in chosen]
        server = module.InferenceServer(("127.0.0.1", 0), manifests)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        environment["RESULTS_INFERENCE_ENDPOINT"] = (
            f"http://127.0.0.1:{server.server_port}/v1/inference")
        print(f"Serving selected inference traces on this host at "
              f"{environment['RESULTS_INFERENCE_ENDPOINT']}", flush=True)
    command = [str(ROOT / "run_all_microvm_sessions.sh")]
    for row in selected:
        command.extend(["--session", row["session"]])
    try:
        return subprocess.call(command, env=environment)
    finally:
        if server:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
