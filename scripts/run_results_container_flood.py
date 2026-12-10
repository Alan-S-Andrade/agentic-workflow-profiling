#!/usr/bin/env python3
"""Run selected full-cohort container experiments in sequence."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from build_results_microvm_replay import LAYOUTS
from run_results_container_replay import EXIT_ERRORS, interrupted, load_sessions, prepare_runtime, prepare_services

SCRIPTS = Path(__file__).resolve().parent
TRACES = SCRIPTS.parent / "traces"
MEMINFO_FIELDS = {"MemAvailable", "Cached", "Buffers", "SReclaimable", "AnonPages", "Shmem", "SwapFree"}


def memory_baseline():
    fields = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in MEMINFO_FIELDS:
            fields[key] = int(value.split()[0]) * 1024
    return fields


def drop_host_caches():
    before = memory_baseline()
    with Path("/proc/sys/vm/drop_caches").open("w") as control:
        os.sync()
        control.write("3\n")
    return {"utc": datetime.now(timezone.utc).isoformat(), "drop_caches": 3,
            "before_bytes": before, "after_bytes": memory_baseline()}


def fixture_path(fixtures_dir, workload):
    candidates = [fixtures_dir / f"{workload}.json", fixtures_dir / workload / "fixtures.json"]
    if workload == "tau2-bench":
        candidates.append(TRACES / "container-tau2-fixtures" / "fixtures.json")
    return next((path for path in candidates if path.is_file()), None)


def readiness(catalog, fixtures_dir, workloads, selection=None):
    results = {}
    images = {}
    for name in workloads:
        fixture = fixture_path(fixtures_dir, name)
        ready, blocked = 0, {}
        try:
            sessions = load_sessions(SimpleNamespace(catalog=catalog, workload=name, fixtures=fixture,
                                                    session=selection[name] if selection else None))
        except EXIT_ERRORS as exc:
            results[name] = {"ready": 0, "blocked": {"catalog": str(exc)}}
            continue
        for session, (_, _, runtime) in sessions.items():
            try:
                _, _, config, _ = prepare_runtime(runtime, fixture, images)
                if not config.get("adapter") and name != "mini-swe-agent":
                    raise ValueError("fixture is missing a tool adapter")
                prepare_services(runtime, fixture, images)
            except EXIT_ERRORS as exc:
                blocked[session] = str(exc)
            else:
                ready += 1
        results[name] = {"selected": len(sessions), "ready": ready, "blocked": blocked}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="fresh directory for workload runs")
    parser.add_argument("--catalog", type=Path, default=TRACES / "results-inference-catalog")
    parser.add_argument("--fixtures-dir", type=Path, default=TRACES / "container-fixtures")
    parser.add_argument("--page-sharing-seconds", type=float, default=15)
    parser.add_argument('--freeze-page-samples', action='store_true')
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--no-user-wait", action="store_true")
    parser.add_argument("--workload", action="append", choices=LAYOUTS,
                        help="run only this workload, repeatable in the desired order")
    parser.add_argument("--exclude-workload", action="append", choices=LAYOUTS, default=[])
    parser.add_argument("--cold-start", action="store_true",
                        help="drop host caches before each workload and remove its own /tmp directory on exit")
    parser.add_argument("--check-only", action="store_true", help="report missing fixtures and images, then exit")
    parser.add_argument("--require-ready", action="store_true", help="check all fixtures before starting the batch")
    parser.add_argument("--selection", type=Path, help="JSON workload-to-session-list map for explicit cohorts")
    args = parser.parse_args()
    if not (args.catalog / "inventory.json").is_file():
        parser.error(f"catalog inventory missing: {args.catalog / 'inventory.json'}")
    results = {name: {"status": "pending"} for name in (args.workload or LAYOUTS)
               if name not in args.exclude_workload}
    if not results:
        parser.error("at least one workload must remain")
    selection = json.loads(args.selection.read_text()) if args.selection else None
    if selection is not None:
        for name in results:
            sessions = selection.get(name)
            if (not isinstance(sessions, list) or not sessions or
                    not all(isinstance(session, str) for session in sessions) or
                    len(set(sessions)) != len(sessions)):
                parser.error(f"selection requires distinct session IDs for {name}")
    if args.require_ready or args.check_only:
        checked = readiness(args.catalog, args.fixtures_dir, results, selection)
        blocked = any(row["blocked"] for row in checked.values())
        if blocked or args.check_only:
            print(json.dumps({"workloads": checked}, indent=2))
            return int(blocked)
    if args.output is None or args.output.exists():
        parser.error("use --output with a fresh batch output directory")
    args.output.mkdir(parents=True)
    batch = args.output / "batch-summary.json"

    def save():
        temporary = batch.with_suffix(".tmp")
        temporary.write_text(json.dumps({"cold_start": args.cold_start, "selection": selection,
                                         "workloads": results}, indent=2) + "\n")
        temporary.replace(batch)

    signal.signal(signal.SIGTERM, interrupted)
    save()
    for name, row in results.items():
        fixture = fixture_path(args.fixtures_dir, name)
        output = args.output / name
        log = args.output / f"{name}.log"
        command = [sys.executable, "-B", str(SCRIPTS / "run_results_container_replay.py"),
                   "--catalog", str(args.catalog), "--workload", name, "--output", str(output),
                   "--flood", "--page-sharing-seconds", str(args.page_sharing_seconds),
                   "--page-attribution", "--seed", str(args.seed)]
        if args.no_user_wait:
            command.append("--no-user-wait")
        if args.freeze_page_samples:
            command.append('--freeze-page-samples')
        for session in selection[name] if selection else ():
            command.extend(("--session", session))
        if fixture:
            command.extend(("--fixtures", str(fixture)))
        row.update(status="running", log=log.name, fixtures=str(fixture) if fixture else None)
        save()
        print(f"{name}: starting (log {log})", flush=True)
        try:
            with ExitStack() as resources:
                stream = resources.enter_context(log.open("w"))
                env = None
                if args.cold_start:
                    scratch = resources.enter_context(TemporaryDirectory(prefix="results-container-flood-", dir="/tmp"))
                    env = {**os.environ, "TMPDIR": scratch, "TMP": scratch, "TEMP": scratch}
                    row["cache_reset"] = drop_host_caches()
                    save()
                child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                         start_new_session=True, env=env)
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
        if args.cold_start and row["status"] != "completed":
            print(f"Stopped cold-start batch after {name}; see {log} and {batch}.", file=sys.stderr)
            break
    print(batch)
    return int(any(row["status"] != "completed" for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
