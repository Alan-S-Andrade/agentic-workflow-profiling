#!/usr/bin/env python3
"""Replay 50 random sessions, or the sessions missing from that first run."""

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
    parser.add_argument("--count", type=int, help="number of distinct random sessions (default: 50)")
    parser.add_argument("--seed", type=int, help="repeat a selection; omitted uses a fresh random seed")
    parser.add_argument("--remaining", action="store_true",
                        help="run sessions absent from the saved 50-session selection")
    parser.add_argument("--completed-selection", type=Path,
                        default=ROOT / "replay-random-50-selection.json")
    parser.add_argument("--completed-report", type=Path,
                        default=ROOT / "replay-random-50-report.json")
    parser.add_argument("--selection-output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--runs-dir", type=Path)
    parser.add_argument("--inference-endpoint",
                        help="use an existing /v1/inference endpoint instead of starting one locally")
    parser.add_argument("--exact-output", action="store_true",
                        help="require bytewise tool output equality; operational checks are the default")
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
    if args.remaining:
        if args.count is not None or args.seed is not None:
            parser.error("--remaining uses every missing session; omit --count and --seed")
        try:
            prior = json.loads(args.completed_selection.read_text())
            prior_report = json.loads(args.completed_report.read_text())
        except (OSError, ValueError) as exc:
            parser.error(f"cannot read completed 50-session run: {exc}")
        completed = {row["session"] for row in prior["sessions"]}
        report_rows = {row["session"]: row for row in prior_report["sessions"]}
        if len(completed) != 50 or set(report_rows) != completed:
            parser.error("saved selection and report must describe the same 50 sessions")
        for session in completed:
            row = report_rows[session]
            try:
                receipt = json.loads((Path(row["run_dir"]) / "receipt.json").read_text())
            except (OSError, ValueError, KeyError) as exc:
                parser.error(f"missing completion receipt for {session}: {exc}")
            if (receipt.get("status") != "completed"
                    or receipt.get("inference_calls") != row["expected_inference_calls"]
                    or receipt.get("tool_calls") != row["expected_tool_calls"]):
                parser.error(f"previous run did not complete all calls for {session}")
        pool_sessions = {row["session"] for row in candidates}
        if not completed <= pool_sessions:
            parser.error("saved selection contains sessions outside the configured pool")
        chosen = pool_sessions - completed
        seed = None
    else:
        count = args.count if args.count is not None else 50
        if not 1 <= count <= len(candidates):
            parser.error(f"--count must be between 1 and {len(candidates)}")
        seed = args.seed if args.seed is not None else secrets.randbits(64)
        chosen = {row["session"] for row in random.Random(seed).sample(candidates, count)}

    selected = [{"session": row["session"], "workload": row["workload"],
                 "trace_id": row["trace_id"]}
                for row in candidates if row["session"] in chosen]
    name = "replay-remaining" if args.remaining else "replay-random-50"
    selection_output = args.selection_output or ROOT / f"{name}-selection.json"
    report = args.report or ROOT / f"{name}-report.json"
    runs_dir = args.runs_dir or ROOT / f"{name}-runs"
    selection_output.parent.mkdir(parents=True, exist_ok=True)
    selection_output.write_text(json.dumps({
        "mode": "remaining" if args.remaining else "random",
        "seed": seed, "pool_size": len(candidates), "sample_size": len(selected),
        "excluded_sessions": 50 if args.remaining else 0,
        "sessions": selected,
    }, indent=2) + "\n")
    if args.remaining:
        print(f"Selected all {len(selected)} untested sessions from the {len(candidates)}-session pool.", flush=True)
    else:
        print(f"Selected {len(selected)} of {len(candidates)} sessions (seed {seed}).", flush=True)
    print(f"Selection: {selection_output.resolve()}", flush=True)
    for row in selected:
        print(row["session"], flush=True)
    if args.dry_run:
        return 0

    environment = os.environ.copy()
    environment["MICROVM_REPLAY_REPORT"] = str(report.resolve())
    environment["MICROVM_REPLAY_RUNS_DIR"] = str(runs_dir.resolve())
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
    if not args.exact_output:
        command.append("--operational-only")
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
