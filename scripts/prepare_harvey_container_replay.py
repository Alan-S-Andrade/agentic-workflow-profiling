#!/usr/bin/env python3
"""Prepare native container fixtures for recorded Harvey Labs sessions."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from run_results_container_replay import DOCKER, prepare_runtime, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = Path(__file__).with_name("results_harvey_container_adapter.py").resolve()
DOCKER = ["sudo", "-n", *DOCKER]


def probe(path, runtime, fixture_path, event, expected):
    image, python, config, mounts = prepare_runtime(runtime, fixture_path,
                                                    {runtime["image"]: runtime["image"]})
    result = subprocess.run([*DOCKER, "run", "--rm", "-i", "--network", "none", "--user", "0",
                             "-w", config["workdir"], *mounts, "--entrypoint", python, image,
                             *config["adapter"][1:]],
                            input=json.dumps(event) + "\n", capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"Harvey adapter failed for {path}")
    output = json.loads(result.stdout)["output"]
    if not isinstance(output, str):
        raise ValueError("Harvey adapter returned an unexpected output type")
    if output == expected:
        return "matched"
    if event["name"] == "glob" and isinstance(expected, str):
        if Counter(output.splitlines()) == Counter(expected.splitlines()):
            return "same-lines-different-order"
    return "different-error-state" if isinstance(expected, str) and (
        expected.startswith("Error:") != output.startswith("Error:")
    ) else "output-drift"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "traces/results-inference-catalog")
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", default="ghcr.io/harveyai/lab-sandbox:latest")
    parser.add_argument("--smoke-test", action="store_true", help="execute the first recorded tool in each session")
    args = parser.parse_args()
    source = args.source.resolve()
    if not (source / "lab_core/harness/tools.py").is_file():
        parser.error("source must contain the Harvey lab_core harness")
    image = subprocess.check_output([*DOCKER, "image", "inspect", "--format", "{{.Id}}",
                                     args.image], text=True).strip()
    rows = [row for row in read_json(args.catalog / "inventory.json") if row["workload"] == "harvey-labs"]
    if not rows:
        parser.error("catalog has no Harvey sessions")
    args.output.mkdir(parents=True, exist_ok=True)
    fixtures = {}
    report = {}
    for row in rows:
        session = row["session"]
        recorded = (args.results / session).with_name("config.json").resolve()
        config = read_json(recorded)
        task = (source / "tasks" / config["task"] / "task.json").resolve()
        try:
            task.relative_to(source / "tasks")
            task_data = read_json(task)
            documents = (task.parent / (task_data.get("docs_dir") or "documents")).resolve()
            documents.relative_to(source / "tasks")
            if not documents.is_dir():
                raise ValueError(f"missing documents directory: {documents}")
        except (OSError, ValueError) as exc:
            report[session] = {"status": "missing-source", "reason": str(exc)}
            continue
        python = "/usr/local/bin/python3"
        fixtures[session] = {
            "image": image, "python": python, "workdir": "/workspace",
            "adapter": [python, "/harvey-replay/adapter.py"],
            "files": {"/workspace/documents": str(documents), "/harvey-source/lab_core": str(source / "lab_core"),
                      "/harvey-replay/adapter.py": str(ADAPTER), "/harvey-replay/session.json": str(recorded)},
        }
        report[session] = {"status": "configured", "task": config["task"]}
    fixture_path = args.output / "fixtures.json"
    if args.smoke_test:
        manifests = {row["session"]: args.catalog / row["manifest"] for row in rows}

        def check(item):
            session, runtime = item
            source_trace = args.results / session
            try:
                event = next(event for event in read_json(manifests[session])["events"] if event["kind"] == "tool")
                with source_trace.open() as stream:
                    expected = next(r["result"] for line in stream if (r := json.loads(line)).get("role") == "tool")
                return session, probe(source_trace, runtime, fixture_path, event, expected), None
            except (KeyError, OSError, StopIteration, ValueError, subprocess.SubprocessError) as exc:
                return session, "failed", str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            for session, status, error in pool.map(check, list(fixtures.items())):
                report[session]["smoke_test"] = status
                if status in ("failed", "different-error-state"):
                    report[session].update(status="failed", reason=error or status)
                    del fixtures[session]
                print(status, session, flush=True)
    write_json(fixture_path, fixtures)
    write_json(args.output / "container-preparation.json", report)
    print(f"{len(fixtures)}/{len(rows)} Harvey fixtures configured")
    return int(len(fixtures) != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
