#!/usr/bin/env python3
"""Validate tau2 simulator outputs and prepare per-session offline Cloud Hypervisor disks."""
import argparse
import csv
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from build_results_microvm_replay import make_disk, write_json
from run_results_microvm_replay import materialize_disk, read_disk

DOCKER = ["sudo", "-n", "docker"]
ADAPTER = Path(__file__).with_name("results_tau2_replay_adapter.py").resolve()


def read_json(path):
    return json.loads(path.read_text())


def decoded(content):
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return content


def validate(image, config_path, calls, events, persona_name_correction=False):
    payload = "".join(json.dumps(event) + "\n" for event in events)
    result = subprocess.run(
        [*DOCKER, "run", "--rm", "-i", "--network", "none",
         "-v", f"{config_path.resolve()}:/app/replay-task.json:ro",
         "-v", f"{ADAPTER}:/app/replay-adapter.py:ro", image, "python3", "/app/replay-adapter.py"],
        input=payload, capture_output=True, text=True, timeout=120,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr else "adapter failed")
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    if len(replies) != len(calls):
        raise ValueError("adapter response count differs from tool recording")
    differences = []
    for i, (row, reply) in enumerate(zip(calls, replies), 1):
        expected = decoded(row["response"]["content"])
        actual = decoded(reply["output"])
        errors_match = bool(row["response"].get("error")) == reply["tool_error"]
        if expected == actual and errors_match:
            continue
        difference = {"action": i, "tool": row["call"]["name"]}
        if (persona_name_correction and errors_match and difference["tool"] == "get_customer_by_phone"
                and isinstance(expected, dict) and isinstance(actual, dict)
                and expected.get("customer_id") and expected.get("full_name")
                and expected == {**actual, "full_name": expected["full_name"]}):
            difference["localized_customer_id"] = expected["customer_id"]
        differences.append(difference)
    return differences


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="results-replay/tau2:all",
                        help="local simulator image containing airline, retail, and telecom data")
    parser.add_argument("--source", type=Path, default=Path("traces/results-inference-catalog"))
    parser.add_argument("--output", type=Path, default=Path("traces/results-replay-disks-tau2"))
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--jobs", type=int, default=6)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--validate-only", action="store_true")
    mode.add_argument("--container-fixtures", action="store_true",
                      help="save verified OCI runtime fixtures and session state")
    parser.add_argument("--run", action="append", help="prepare just this run ID, repeatable")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    targets = [row for row in read_json(args.source / "inventory.json") if row["workload"] == "tau2-bench"]
    if args.run:
        targets = [row for row in targets if Path(row["session"]).parent.name in args.run]
        missing = set(args.run) - {Path(row["session"]).parent.name for row in targets}
        if missing:
            parser.error(f"unknown tau2 runs: {', '.join(sorted(missing))}")
    if not targets:
        parser.error("no matching tau2 runs")
    with (args.results / "tau2-bench/luna-6-high/sessions.csv").open(newline="") as stream:
        recorded_tasks = {row["run_id"]: row["task"] for row in csv.DictReader(stream)}
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output) as temp:
        temp = Path(temp)
        template = temp / "disk.ext4"
        runtime = {"image": args.image, "python": "/usr/local/bin/python3",
                   "workdir": "/app", "adapter": ["/app/adapter"]}
        if not (args.validate_only or args.container_fixtures):
            model = read_json(args.source / targets[0]["manifest"])
            model["runtime"] = runtime
            write_json(temp / "base.json", model)
            make_disk(args.image, temp / "base.json", template, 128, DOCKER)
            descriptor = json.loads(read_disk(template, "manifest.json"))
            runtime = descriptor["runtime"]

        def prepare(row):
            summary = {**row, "status": "build-failed"}
            source = args.results / row["session"]
            try:
                domain, task = recorded_tasks[f"runs/{source.parent.name}"].split("/", 1)
                summary.update(domain=domain, task=task)
                calls = [json.loads(line) for line in source.read_text().splitlines() if line.strip()]
                manifest = read_json(args.source / row["manifest"])
                result = read_json(source.with_name("result.json"))
                if str(result["task_id"]) != task:
                    raise ValueError("task ID differs between session CSV and result")
                manifest["runtime"] = runtime
                events = [event for event in manifest["events"] if event["kind"] == "tool"]
                with TemporaryDirectory(dir=temp) as folder:
                    folder = Path(folder)
                    config = folder / "replay-task.json"
                    task_config = {"domain": domain, "task": task, "calls": [r["call"] for r in calls]}
                    write_json(config, task_config)
                    persona = ((result.get("language_context") or {}).get("persona") or {}).get("persona_id")
                    mismatches = validate(args.image, config, calls, events, domain == "telecom" and bool(persona))
                    if mismatches and all("localized_customer_id" in mismatch for mismatch in mismatches):
                        task_config.update(persona=persona, localized_customer_ids=sorted({
                            mismatch["localized_customer_id"] for mismatch in mismatches
                        }))
                        write_json(config, task_config)
                        mismatches = validate(args.image, config, calls, events)
                        if not mismatches:
                            summary["seed_adjustment"] = "restored the recorded caller persona in the simulator database"
                    summary.update(tool_calls=len(calls), mismatches=mismatches)
                    if mismatches or args.validate_only:
                        summary["status"] = "response-drift" if mismatches else "verified"
                        return summary
                    if args.container_fixtures:
                        state = args.output / Path(row["manifest"]).parent / "replay-task.json"
                        state.parent.mkdir(parents=True, exist_ok=True)
                        write_json(state, task_config)
                        summary["status"] = "verified"
                        summary["fixture"] = {
                            **runtime, "adapter": ["/usr/local/bin/python3", "/app/replay-adapter.py"],
                            "files": {"/app/replay-task.json": str(state.relative_to(args.output)),
                                      "/app/replay-adapter.py": str(ADAPTER)},
                        }
                        return summary
                    host = args.output / row["manifest"]
                    host.parent.mkdir(parents=True, exist_ok=True)
                    disk = folder / "disk.ext4"
                    materialize_disk(template, disk)
                    embedded = {**manifest}
                    del embedded["events"]
                    embedded["runtime_image_id"] = descriptor["runtime_image_id"]
                    write_json(folder / "manifest.json", embedded)
                    shutil.copyfile(ADAPTER, folder / "adapter")
                    (folder / "debugfs").write_text(
                        "rm /results-replay/manifest.json\n"
                        "write manifest.json /results-replay/manifest.json\n"
                        "write replay-task.json /app/replay-task.json\n"
                        "rm /app/adapter\n"
                        "write adapter /app/adapter\n"
                        "set_inode_field /app/adapter mode 0100755\n"
                    )
                    subprocess.run(["debugfs", "-w", "-f", "debugfs", str(disk.resolve())],
                                   cwd=folder, capture_output=True, check=True)
                    if json.loads(read_disk(disk, "manifest.json")) != embedded:
                        raise ValueError("disk descriptor failed verification")
                    for guest_path, source_path in (("replay-task.json", config), ("adapter", ADAPTER)):
                        saved = subprocess.check_output(
                            ["debugfs", "-R", f"cat /app/{guest_path}", str(disk)], stderr=subprocess.DEVNULL,
                        )
                        if saved != source_path.read_bytes():
                            raise ValueError(f"disk {guest_path} failed verification")
                    packed = folder / "disk.ext4.zst"
                    subprocess.run(["zstd", "-q", "-1", str(disk), "-o", str(packed)], check=True)
                    subprocess.run(["zstd", "-qt", str(packed)], check=True)
                    write_json(host, manifest)
                    packed.replace(host.with_name(packed.name))
                    summary["status"] = "built"
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                summary["reason"] = str(exc)
            return summary

        if args.container_fixtures:
            report = args.output / "container-validation.json"
        else:
            report = args.output / ("validation.json" if args.validate_only else "inventory.json")
        inventory = {row["session"]: row for row in read_json(report)} if args.run and report.exists() else {}
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            for row in pool.map(prepare, targets):
                inventory[row["session"]] = row
                pending = report.with_suffix(".tmp")
                write_json(pending, [inventory[key] for key in sorted(inventory)])
                pending.replace(report)
                print(row["status"], row["session"], row.get("mismatches", []),
                      row.get("reason", ""), flush=True)
        if args.container_fixtures:
            fixtures = args.output / "fixtures.json"
            pending = fixtures.with_suffix(".tmp")
            write_json(pending, {session: row["fixture"] for session, row in sorted(inventory.items())
                                 if "fixture" in row})
            pending.replace(fixtures)
            return int(any(inventory[row["session"]]["status"] != "verified" for row in targets))


if __name__ == "__main__":
    raise SystemExit(main())
