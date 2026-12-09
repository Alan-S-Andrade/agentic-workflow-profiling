#!/usr/bin/env python3
"""Run all six full-cohort container experiments in sequence."""
import argparse
import json
import signal
import subprocess
import sys
from pathlib import Path

from build_results_microvm_replay import LAYOUTS
from run_results_container_replay import interrupted

SCRIPTS = Path(__file__).resolve().parent
TRACES = SCRIPTS.parent / "traces"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="fresh directory for workload runs")
    parser.add_argument("--catalog", type=Path, default=TRACES / "results-inference-catalog")
    parser.add_argument("--fixtures-dir", type=Path, default=TRACES / "container-fixtures")
    parser.add_argument("--page-sharing-seconds", type=float, default=15)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--no-user-wait", action="store_true")
    args = parser.parse_args()
    if not (args.catalog / "inventory.json").is_file():
        parser.error(f"catalog inventory missing: {args.catalog / 'inventory.json'}")
    if args.output.exists():
        parser.error("use a fresh batch output directory")
    args.output.mkdir(parents=True)
    results = {name: {"status": "pending"} for name in LAYOUTS}
    batch = args.output / "batch-summary.json"

    def save():
        temporary = batch.with_suffix(".tmp")
        temporary.write_text(json.dumps({"workloads": results}, indent=2) + "\n")
        temporary.replace(batch)

    signal.signal(signal.SIGTERM, interrupted)
    save()
    for name, row in results.items():
        candidates = [args.fixtures_dir / f"{name}.json", args.fixtures_dir / name / "fixtures.json"]
        if name == "tau2-bench":
            candidates.append(TRACES / "container-tau2-fixtures" / "fixtures.json")
        fixture = next((path for path in candidates if path.is_file()), None)
        output = args.output / name
        log = args.output / f"{name}.log"
        command = [sys.executable, "-B", str(SCRIPTS / "run_results_container_replay.py"),
                   "--catalog", str(args.catalog), "--workload", name, "--output", str(output),
                   "--flood", "--page-sharing-seconds", str(args.page_sharing_seconds),
                   "--page-attribution", "--seed", str(args.seed)]
        if args.no_user_wait:
            command.append("--no-user-wait")
        if fixture:
            command.extend(("--fixtures", str(fixture)))
        row.update(status="running", log=log.name, fixtures=str(fixture) if fixture else None)
        save()
        print(f"{name}: starting (log {log})", flush=True)
        try:
            with log.open("w") as stream:
                child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    status = child.wait()
                except KeyboardInterrupt:
                    child.terminate()
                    child.wait()
                    raise
        except KeyboardInterrupt:
            row["status"] = "interrupted"
            save()
            return 130
        except OSError as exc:
            row.update(status="failed", error=str(exc))
        else:
            row.update(status="completed" if status == 0 else "failed", returncode=status)
        summary = output / "summary.json"
        if summary.is_file():
            row["summary"] = str(summary.relative_to(args.output))
        print(f"{name}: {row['status']}", flush=True)
        save()
    print(batch)
    return int(any(row["status"] != "completed" for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
