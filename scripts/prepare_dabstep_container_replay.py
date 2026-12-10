#!/usr/bin/env python3
"""Prepare and check DABstep OCI replay fixtures against the recorded interpreter."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import uuid

from run_results_container_replay import DOCKER, prepare_runtime, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = Path(__file__).with_name("results_dabstep_guest_adapter.py").resolve()
DOCKER = ["sudo", "-n", *DOCKER]


def verify_context(source, provenance):
    for line in (provenance / "context_files.sha256").read_text().splitlines():
        expected, filename = line.split()
        artifact = source / Path(filename).name
        if sha256(artifact.read_bytes()).hexdigest() != expected:
            raise ValueError(f"DABstep context checksum differs: {artifact}")


def validate(runtime, fixture_path, image, calls, events, timeout):
    _, python, config, mounts = prepare_runtime(runtime, fixture_path, {runtime["image"]: image})
    name = "dabstep-fixture-" + uuid.uuid4().hex[:12]
    try:
        result = subprocess.run([*DOCKER, "run", "--rm", "--name", name, "-i", "--network", "none",
                                 "--user", "0", "-w", config["workdir"], *mounts, "--entrypoint", python,
                                 image, *config["adapter"][1:]],
                                input="".join(json.dumps(event) + "\n" for event in events),
                                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        subprocess.run([*DOCKER, "rm", "-f", name], capture_output=True, timeout=30)
        raise ValueError(f"interpreter validation exceeded {timeout:g} seconds") from exc
    if result.returncode:
        raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr else "adapter failed")
    observed = [json.loads(line) for line in result.stdout.splitlines()]
    if len(observed) != len(calls) or len(events) != len(calls):
        raise ValueError("recorded and replayed tool counts differ")
    errors = []
    drift = []
    for index, (recorded, actual) in enumerate(zip(calls, observed), 1):
        if ("error" in recorded) != ("error" in actual):
            errors.append(index)
        if "error" in recorded:
            expected = {"error": recorded["error"]["message"]}
        else:
            expected = {"output": recorded["output"], "execution_logs": recorded["execution_logs"],
                        "final": recorded["is_final_answer"]}
        if any(actual.get(key) != value for key, value in expected.items()):
            drift.append(index)
    return {"tool_calls": len(calls), "error_state_drift": errors, "output_drift": drift}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "traces/results-inference-catalog")
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--context", type=Path, required=True, help="upstream DABstep files directory")
    parser.add_argument("--output", type=Path, required=True, help="fresh fixture directory")
    parser.add_argument("--image", default="results-replay/dabstep:py310")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=300, help="validation deadline per session in seconds")
    parser.add_argument("--session", action="append", help="validate only this exact session ID, repeatable")
    args = parser.parse_args()
    rows = [row for row in read_json(args.catalog / "inventory.json") if row["workload"] == "DABstep"]
    if args.session:
        selected = set(args.session)
        rows = [row for row in rows if row["session"] in selected]
        if len(rows) != len(selected):
            parser.error("a selected session is missing from the DABstep catalog")
    if not rows:
        parser.error("no DABstep sessions in the catalog")
    if min(args.jobs, args.timeout) < 1:
        parser.error("--jobs and --timeout must be positive")
    args.output.mkdir(parents=True, exist_ok=bool(args.session))
    provenance_dirs = {(args.results / row["session"]).parents[2] / "provenance" for row in rows}
    context = args.output / "context"
    context.mkdir(exist_ok=bool(args.session))
    for provenance in provenance_dirs:
        verify_context(args.context, provenance)
        for line in (provenance / "context_files.sha256").read_text().splitlines():
            filename = Path(line.split()[1]).name
            shutil.copyfile(args.context / filename, context / filename)
        verify_context(context, provenance)
    fixture_path = args.output / "fixtures.json"
    report_path = args.output / "container-validation.json"
    image = subprocess.check_output([*DOCKER, "image", "inspect", "--format", "{{.Id}}", args.image],
                                    text=True).strip()

    def prepare(row):
        session = row["session"]
        source = args.results / session
        provenance = source.parents[2] / "provenance"
        python = "/usr/local/bin/python3"
        runtime = {"image": image, "python": python, "workdir": "/app",
                   "adapter": [python, "/app/adapter.py"],
                   "files": {"/app/data/context": "context", "/app/adapter.py": str(ADAPTER),
                             **{f"/app/{name}": str((provenance / name).resolve()) for name in
                                ("fixed_interpreter.py", "smolagents_v1_26_0_executor.py")}}}
        result = {"session": session}
        try:
            events = [event for event in read_json(args.catalog / row["manifest"])["events"]
                      if event["kind"] == "tool"]
            calls = [item for line in source.read_text().splitlines() if line.strip()
                     if (item := json.loads(line)).get("event") == "tool_call"]
            result.update(validate(runtime, fixture_path, image, calls, events, args.timeout))
        except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
            result.update(status="failed", error=str(exc))
            return result, None
        if result["error_state_drift"]:
            return {**result, "status": "error-state-drift"}, None
        return {**result, "status": "completed" if result["output_drift"] else "verified"}, runtime

    fixtures = read_json(fixture_path) if fixture_path.is_file() else {}
    statuses = {item["session"]: item for item in read_json(report_path)} if report_path.is_file() else {}
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for result, runtime in pool.map(prepare, rows):
            session = result["session"]
            statuses[session] = result
            if runtime:
                fixtures[session] = runtime
            else:
                fixtures.pop(session, None)
            print(result["status"], session, result.get("error", ""), flush=True)
            write_json(fixture_path, fixtures)
            write_json(report_path, list(statuses.values()))
    return int(any(row["session"] not in fixtures for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
