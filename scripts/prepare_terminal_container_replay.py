#!/usr/bin/env python3
"""Build Terminal-Bench runtimes from the recorded task snapshots."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess

from run_results_container_replay import DOCKER, mount, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
DOCKER = ["sudo", "-n", *DOCKER]
ADAPTER = Path(__file__).with_name("results_terminal_guest_adapter.py").resolve()


def prepare_task(task, environment, output):
    digest = hashlib.sha256()
    for path in sorted(environment.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(environment)).encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    image = f"results-replay/terminal-{task}:{digest.hexdigest()[:12]}"
    compose = environment / "docker-compose.yaml"
    plan = None
    main = {}
    if compose.is_file():
        project = output / task
        project.mkdir(parents=True, exist_ok=True)
        build = json.loads(subprocess.check_output([*DOCKER, "compose", "--file", compose,
                                                    "config", "--no-consistency", "--format", "json"], text=True))
        services = build["services"]
        main = services["main"]
        main.setdefault("build", {"context": str(environment.resolve()), "dockerfile": "Dockerfile"})
        for service, spec in services.items():
            if "build" in spec:
                spec["build"]["network"] = "host"
                spec["image"] = image if service == "main" else f"{image}-{service}"
        image = main["image"]
        build_file = project / "build.json"
        write_json(build_file, build)
        subprocess.run([*DOCKER, "compose", "--file", build_file, "build"], check=True)
        plan = project / "services.json"
        write_json(plan, {"services": {name: {k: v for k, v in spec.items() if k != "build"}
                                       for name, spec in services.items() if name != "main"}})
    else:
        subprocess.run([*DOCKER, "build", "--tag", image, str(environment)], check=True)

    python_probe = [*DOCKER, "run", "--rm", "--network", "none", "--entrypoint", "/bin/sh"]
    probe = subprocess.run([*python_probe, image, "-c", "test -x /bin/bash && command -v python3"],
                           text=True, capture_output=True, timeout=45)
    if probe.returncode:
        harness = image + "-python"
        subprocess.run([*DOCKER, "build", "--tag", harness, "-"], text=True, check=True,
                       input=(f"FROM {image}\nRUN apt-get update && apt-get install -y --no-install-recommends "
                              "python3 bash && rm -rf /var/lib/apt/lists/*\n"))
        image = harness
    details, = json.loads(subprocess.check_output([*DOCKER, "image", "inspect", image], text=True))
    python = subprocess.check_output(
        [*python_probe, details["Id"], "-c", "test -x /bin/bash && command -v python3"],
        text=True, timeout=45,
    ).strip()
    adapter = "/terminal-replay/adapter.py"
    workdir = main.get("working_dir") or details["Config"]["WorkingDir"] or "/"
    commands = ("replay_probe=container\n", "printf 'probe_%s_ok\\n' \"$replay_probe\"\n")
    smoke = "".join(json.dumps({"name": "terminal", "arguments": {"keystrokes": command,
                                                                 "min_wait_seconds": 0.5}}) + "\n"
                    for command in commands)
    tested = subprocess.run([*DOCKER, "run", "--rm", "-i", "--network", "none", "--user", "0",
                             "--workdir", workdir, *mount(ADAPTER, adapter), "--entrypoint", python,
                             details["Id"], adapter, "--local"],
                            input=smoke, text=True, capture_output=True, timeout=45)
    observed = [json.loads(line) for line in tested.stdout.splitlines()]
    if tested.returncode or len(observed) != len(commands) or "probe_container_ok" not in observed[-1]["output"]:
        raise ValueError(tested.stderr.strip() or "terminal state probe failed")
    fixture = {"image": details["Id"], "python": python, "workdir": workdir,
               "adapter": [python, adapter, "--local"], "files": {adapter: str(ADAPTER)}}
    if plan:
        fixture.update(service_plan=str(plan.relative_to(output)), env=main.get("environment", {}))
    return fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "traces/results-inference-catalog")
    parser.add_argument("--results", type=Path, default=ROOT / "results/terminal-bench/luna-6-high")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--task", action="append", help="build only this recorded task, repeatable")
    args = parser.parse_args()
    trials = {row["directory"]: row["task"] for row in read_json(args.results / "manifest.json")["trials"]}
    pending = {}
    for row in read_json(args.catalog / "inventory.json"):
        if row["workload"] != "terminal-bench":
            continue
        relative = Path(row["session"]).parent.relative_to("terminal-bench/luna-6-high")
        task = trials[str(relative)]
        if not args.task or task in args.task:
            pending.setdefault(task, []).append(row["session"])
    if not pending or set(args.task or ()) - pending.keys():
        parser.error("task selection did not match the Terminal-Bench catalog")
    args.output.mkdir(parents=True, exist_ok=True)
    preparation_lock = (args.output / ".preparation.lock").open("a")
    fcntl.flock(preparation_lock, fcntl.LOCK_EX)
    fixtures_path = args.output / "fixtures.json"
    report_path = args.output / "container-preparation.json"
    fixtures = read_json(fixtures_path) if fixtures_path.is_file() else {}
    report = read_json(report_path) if report_path.is_file() else {}
    for task, sessions in sorted(pending.items()):
        environment = args.results / "tasks" / task / "environment"
        try:
            fixture = prepare_task(task, environment, args.output)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            report[task] = {"status": "build-failed", "sessions": sessions, "error": str(exc)}
            for session in sessions:
                fixtures.pop(session, None)
        else:
            fixtures.update(dict.fromkeys(sessions, fixture))
            report[task] = {"status": "configured", "sessions": sessions, "image": fixture["image"]}
        print(task, report[task]["status"], flush=True)
        write_json(fixtures_path, fixtures)
        write_json(report_path, report)
    write_json(report_path, report)
    return int(any(report[task]["status"] != "configured" for task in pending))


if __name__ == "__main__":
    raise SystemExit(main())
