#!/usr/bin/env python3
"""Fetch the six workload repositories and prepare verified per-session VM inputs.

This creates one pinned source checkout per workload and an environment.json for
every selected trace. --build-data-disks puts the fetched source and session
descriptors into read-only ext4 data disks that can be attached to a microVM.
It does not claim that a Git checkout alone reproduces an OCI runtime or a
seeded service: unresolved inputs are recorded as blockers in the report.
"""

from __future__ import annotations

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile


ROOT = Path(__file__).resolve().parent
RESULTS = ROOT.parent / "results"
CATALOG = ROOT / "results-inference-catalog"
REPOS = {
    "terminal-bench": "https://github.com/harbor-framework/terminal-bench.git",
    "harvey-labs": "https://github.com/harveyai/harvey-labs.git",
    "mini-swe-agent": "https://github.com/SWE-agent/mini-swe-agent.git",
    "DABstep": "https://github.com/EnvCommons/DABStep.git",
    "EnterpriseOps-Gym": "https://github.com/ServiceNow/EnterpriseOps-Gym.git",
    "tau2-bench": "https://github.com/sierra-research/tau2-bench.git",
}
ENTERPRISE_IMAGE_DOMAINS = {
    "gym-teams-mcp": "teams",
    "sn-csm-server": "csm",
    "gym-email-mcp": "email",
    "gym-itsm-mcp": "itsm",
    "gym-calendar": "calendar",
    "sn-hr-internal": "hr",
    "gym-google-drive-mcp": "drive",
}


def command(*argv: str, cwd: Path | None = None) -> str:
    return subprocess.check_output(argv, cwd=cwd, text=True, stderr=subprocess.PIPE).strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def save(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


def latest_commit(url: str) -> str:
    lines = command("git", "ls-remote", "--symref", url, "HEAD").splitlines()
    refs = [line.split()[0] for line in lines if re.match(r"^[0-9a-f]{40}\s+HEAD$", line)]
    if len(refs) != 1:
        raise ValueError(f"cannot identify default branch HEAD for {url}")
    return refs[0]


def fetch_repo(name: str, cache: Path, offline: bool) -> dict:
    url = REPOS[name]
    folder = cache / name
    if not folder.is_dir():
        if offline:
            raise FileNotFoundError(f"offline checkout missing: {folder}")
        folder.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", url, str(folder)], check=True)
    origin = command("git", "-C", str(folder), "remote", "get-url", "origin")
    if origin != url:
        raise ValueError(f"{folder}: origin is {origin}, expected {url}")
    if command("git", "-C", str(folder), "status", "--porcelain"):
        raise ValueError(f"{folder}: checkout has local changes")
    if not offline:
        commit = latest_commit(url)
        if command("git", "-C", str(folder), "rev-parse", "HEAD") != commit:
            subprocess.run(["git", "-C", str(folder), "fetch", "--depth", "1", "origin", commit], check=True)
            subprocess.run(["git", "-C", str(folder), "checkout", "--detach", commit], check=True)
    commit = command("git", "-C", str(folder), "rev-parse", "HEAD")
    return {"url": url, "commit": commit, "path": str(folder.resolve())}


def file_record(path: Path) -> dict:
    return {"path": str(path.resolve()), "sha256": sha256(path), "bytes": path.stat().st_size}


def tree_differences(left: Path, right: Path) -> list[str]:
    if not left.is_dir() or not right.is_dir():
        return ["task directory missing"]
    a = {str(p.relative_to(left)): p for p in left.rglob("*") if p.is_file()}
    b = {str(p.relative_to(right)): p for p in right.rglob("*") if p.is_file()}
    differences = [f"only in recorded copy: {key}" for key in sorted(a.keys() - b.keys())]
    differences += [f"only in latest GitHub: {key}" for key in sorted(b.keys() - a.keys())]
    differences += [f"changed: {key}" for key in sorted(a.keys() & b.keys()) if sha256(a[key]) != sha256(b[key])]
    return differences


def task_id_for_tau(session: str, lookup: dict[str, str]) -> tuple[str, str]:
    run = Path(session).parent.name
    name = lookup[f"runs/{run}"]
    return tuple(name.split("/", 1))


def inspect_session(row: dict, repos: dict, tau_tasks: dict, enterprise: dict, terminal: dict) -> dict:
    session, workload = row["session"], row["workload"]
    source = RESULTS / session
    manifest = CATALOG / row["manifest"]
    repo = Path(repos[workload]["path"])
    result = {"session": session, "workload": workload, "trace_id": json.loads(manifest.read_text())["trace_id"],
              "repository": repos[workload], "trace": file_record(source),
              "manifest": file_record(manifest), "inputs": {}, "required_images": [], "blockers": [],
              "guest_data_mount": "/replay-source"}
    inputs, blockers = result["inputs"], result["blockers"]
    if workload == "DABstep":
        provenance = source.parents[2] / "provenance"
        checksums = provenance / "context_files.sha256"
        inputs["context_checksum_manifest"] = file_record(checksums)
        matched = []
        for line in checksums.read_text().splitlines():
            digest, relative = line.split(None, 1)
            source_file = repo / "files" / Path(relative).name
            if not source_file.is_file() or sha256(source_file) != digest:
                blockers.append(f"DABstep context differs: {relative.strip()}")
            else:
                matched.append({"guest_path": relative.strip(), **file_record(source_file)})
        inputs["context_files"] = matched
        for name in ("fixed_interpreter.py", "smolagents_v1_26_0_executor.py", "pip_freeze.txt"):
            path = provenance / name
            if path.is_file():
                inputs[name] = file_record(path)
        inputs["sandbox_dockerfile"] = file_record(repo / "sandbox.dockerfile")
        inputs["workdir"] = "/app"
    elif workload == "mini-swe-agent":
        with source.open() as stream:
            start = next(json.loads(line) for line in stream if json.loads(line).get("event") == "run_start")
        environment = start["info"]["config"]["environment"]
        image = environment.get("image")
        inputs["recorded_environment"] = environment
        if not image:
            blockers.append("recorded OCI image missing")
        else:
            result["required_images"].append(image)
            blockers.append("recorded SWE-bench OCI image must be pulled and inspected; GitHub source alone is insufficient")
        if "--network=none" not in environment.get("run_args", []):
            blockers.append("external tool responses may require recorded HTTP fixtures")
    elif workload == "harvey-labs":
        config = json.loads((source.parent / "config.json").read_text())
        task_path = repo / "tasks" / config["task"] / "task.json"
        dms = repo / "tasks" / "firm-knowledge" / "dms"
        inputs.update(task=file_record(task_path), task_path=config["task"],
                      documents_path=str(dms.resolve()), sandbox_dockerfile=file_record(repo / "lab_core/sandbox/Dockerfile"))
        result["required_images"].append("ghcr.io/harveyai/lab-sandbox:latest")
        if not dms.is_dir():
            blockers.append("Harvey document collection missing")
        blockers.append("Harvey sandbox image and tool adapter must be built and checked against recorded results")
    elif workload == "tau2-bench":
        domain, task = task_id_for_tau(session, tau_tasks)
        result_data = json.loads((source.parent / "result.json").read_text())
        tasks_file = repo / "data/tau2/domains" / domain / "tasks.json"
        database = repo / "data/tau2/domains" / domain / "db.json"
        tasks = json.loads(tasks_file.read_text())
        if not any(str(item.get("id")) == task for item in tasks):
            blockers.append(f"tau2 task {domain}/{task} missing at latest commit")
        inputs.update(domain=domain, task=task, tasks_file=file_record(tasks_file),
                      recorded_language_context=result_data.get("language_context"),
                      adapter=file_record(ROOT.parent / "scripts/results_tau2_replay_adapter.py"))
        if database.is_file():
            inputs["database"] = file_record(database)
        blockers.append("tau2 simulator and initial state must be validated against recorded tool responses")
    elif workload == "EnterpriseOps-Gym":
        archive = repo / "gym_dbs.zip"
        inputs["seed_archive"] = file_record(archive)
        config = enterprise.get(session)
        if config is None:
            blockers.append("no verified per-session service/seed mapping")
        else:
            with zipfile.ZipFile(archive) as contents:
                members = set(contents.namelist())
            for service in config.values():
                member = service["seed_database_file"]
                if member not in members:
                    blockers.append(f"seed missing from GitHub archive: {member}")
                domain = ENTERPRISE_IMAGE_DOMAINS.get(service["mcp_server_name"])
                if domain is None:
                    blockers.append(f"unknown EnterpriseOps service image: {service['mcp_server_name']}")
                else:
                    result["required_images"].append(
                        f"shivakrishnareddyma225/enterpriseops-gym-mcp-{domain}:latest"
                    )
            inputs["services"] = config
        blockers.append("EnterpriseOps MCP service images must be pulled and seeded in the guest")
    elif workload == "terminal-bench":
        trial = terminal.get(str(source.parent.relative_to(RESULTS / "terminal-bench/luna-6-high")))
        if trial is None:
            blockers.append("trial missing from recorded terminal-bench manifest")
        else:
            task = trial["task"]
            latest = repo / "tasks" / task
            recorded = RESULTS / "terminal-bench/luna-6-high/tasks" / task
            differences = tree_differences(recorded, latest)
            inputs.update(task=task, task_path=str(latest.resolve()), recorded_task_path=str(recorded.resolve()),
                          recorded_task_digest=trial["recorded_task_digest"],
                          source_task_digest=trial["source_task_digest"],
                          environment_dockerfile=file_record(latest / "environment/Dockerfile"))
            if differences:
                blockers.append(f"latest GitHub task differs from recorded snapshot: {len(differences)} files")
                inputs["task_differences"] = differences
                inputs["effective_task_path"] = str(recorded.resolve())
            else:
                inputs["effective_task_path"] = str(latest.resolve())
            if (latest / "environment/docker-compose.yaml").is_file():
                inputs["compose"] = file_record(latest / "environment/docker-compose.yaml")
            blockers.append("task image, terminal adapter, and any Compose services must be started in the guest")
    result["source_inputs_resolved"] = not any(
        phrase in issue for issue in blockers
        for phrase in ("differs", "missing", "no verified", "not found")
    )
    result["source_verified"] = result["source_inputs_resolved"] and workload in (
        "DABstep", "EnterpriseOps-Gym", "terminal-bench"
    )
    result["required_images"] = sorted(set(result["required_images"]))
    result["runtime_ready"] = False
    return result


def build_data_disk(workload: str, source: Path, sessions: list[dict], output: Path, spare_mib: int) -> dict:
    disk = output / workload / "source-data.ext4"
    disk.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=disk.parent) as directory:
        stage = Path(directory)
        tree = stage / "root"
        tree.mkdir()
        shutil.copytree(source, tree / "source", ignore=shutil.ignore_patterns(".git"),
                        copy_function=os.link, symlinks=True)
        descriptors = tree / "sessions"
        descriptors.mkdir()
        for row in sessions:
            save(descriptors / f"{row['trace_id']}.json", row)
            if workload == "DABstep":
                extras = tree / "extras" / row["trace_id"]
                extras.mkdir(parents=True, exist_ok=True)
                for name in ("fixed_interpreter.py", "smolagents_v1_26_0_executor.py", "pip_freeze.txt"):
                    item = row["inputs"].get(name)
                    if item:
                        os.link(item["path"], extras / name)
            elif workload == "terminal-bench" and row["inputs"].get("task_differences"):
                recorded = Path(row["inputs"]["recorded_task_path"])
                target = tree / "extras" / row["trace_id"] / "task"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(recorded, target, copy_function=os.link, symlinks=True)
        used_kib = int(command("du", "-sk", str(tree)).split()[0])
        target = stage / "disk.ext4"
        with target.open("wb") as stream:
            stream.truncate((used_kib + spare_mib * 1024) * 1024)
        subprocess.run(["mkfs.ext4", "-F", "-q", "-d", str(tree), str(target)], check=True)
        target.replace(disk)
    return {"path": str(disk.resolve()), "sha256": sha256(disk), "bytes": disk.stat().st_size}


def docker_command() -> list[str]:
    docker = shutil.which("docker")
    if docker is None:
        raise RuntimeError("Docker CLI is not installed")
    if subprocess.run([docker, "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        return [docker]
    sudo = shutil.which("sudo")
    if sudo and subprocess.run([sudo, "-n", docker, "info"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL).returncode == 0:
        return [sudo, "-n", docker]
    raise RuntimeError("Docker daemon is unavailable to this user and to sudo -n")


def pull_image(docker: list[str], image: str) -> dict:
    subprocess.run([*docker, "pull", image], check=True)
    info = json.loads(command(*docker, "image", "inspect", image))[0]
    return {"image_id": info["Id"], "repo_digests": info.get("RepoDigests", [])}


def build_mini_disk(row: dict, docker: list[str], output: Path, spare_mib: int) -> dict:
    """Export each SWE-bench image once, then derive the trace-specific disks."""
    from build_results_microvm_replay import make_disk
    from run_results_microvm_replay import materialize_disk, read_disk

    env = row["inputs"]["recorded_environment"]
    source = json.loads(Path(row["manifest"]["path"]).read_text())
    source["runtime"] = {"image": env["image"], "workdir": env.get("cwd", "/testbed"),
                         "env": env.get("env", {})}
    target = output / row["session"]
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / "manifest.json"
    save(manifest_path, source)
    packed = target / "disk.ext4.zst"
    if not packed.is_file():
        info = json.loads(command(*docker, "image", "inspect", env["image"]))[0]
        image_key = info["Id"].removeprefix("sha256:")
        templates = output / ".image-templates"
        templates.mkdir(parents=True, exist_ok=True)
        template = templates / f"{image_key}.ext4"
        if not template.is_file():
            make_disk(env["image"], manifest_path, template, spare_mib, docker)
        disk = target / "disk.ext4"
        materialize_disk(template, disk)
        base = json.loads(read_disk(template, "manifest.json"))
        embedded = {key: value for key, value in source.items() if key != "events"}
        embedded["runtime"] = base["runtime"]
        embedded["runtime_image_id"] = base["runtime_image_id"]
        saved = target / "embedded-manifest.json"
        save(saved, embedded)
        instructions = ["rm /results-replay/manifest.json",
                        f"write {saved} /results-replay/manifest.json"]
        command_file = target / "debugfs.commands"
        command_file.write_text("\n".join(instructions) + "\n")
        subprocess.run(["debugfs", "-w", "-f", str(command_file), str(disk)],
                       capture_output=True, check=True)
        if json.loads(read_disk(disk, "manifest.json")) != embedded:
            raise ValueError("mini-swe-agent disk manifest failed verification")
        subprocess.run(["zstd", "-q", "-1", str(disk), "-o", str(packed)], check=True)
        subprocess.run(["zstd", "-qt", str(packed)], check=True)
        disk.unlink()
        saved.unlink()
        command_file.unlink()
    disk = packed
    return {"path": str(disk.resolve()), "sha256": sha256(disk), "bytes": disk.stat().st_size}


def build_mini_image_group(rows: list[dict], docker: list[str], output: Path, spare_mib: int) -> dict:
    """Build traces for one shared OCI image serially; groups can run in parallel."""
    results = {}
    for row in rows:
        try:
            results[row["session"]] = build_mini_disk(row, docker, output, spare_mib)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            results[row["session"]] = {"error": str(exc)}
    return results


def build_dabstep_disk(row: dict, template: Path, output: Path) -> dict:
    """Use the verified DABStep runtime and replace only session state."""
    from run_results_microvm_replay import materialize_disk, read_disk

    target = output / row["session"]
    target.mkdir(parents=True, exist_ok=True)
    packed = target / "disk.ext4.zst"
    manifest_path = target / "manifest.json"
    source = json.loads(Path(row["manifest"]["path"]).read_text())
    if packed.is_file():
        if not manifest_path.is_file() or json.loads(manifest_path.read_text())["trace_id"] != row["trace_id"]:
            raise ValueError(f"existing DABStep disk has a different manifest: {packed}")
        return {"path": str(packed.resolve()), "sha256": sha256(packed), "bytes": packed.stat().st_size}
    if not row["source_verified"]:
        raise ValueError("DABStep context is not verified against the recorded hashes")
    with TemporaryDirectory(dir=target) as directory:
        stage = Path(directory)
        disk = stage / "disk.ext4"
        materialize_disk(template, disk)
        original = json.loads(read_disk(disk, "manifest.json"))
        if original["workload"] != "DABstep" or not original.get("runtime_image_id"):
            raise ValueError("template is not a prepared DABStep replay disk")
        for item in row["inputs"]["context_files"]:
            guest_file = Path(item["guest_path"]).name
            payload = subprocess.check_output(
                ["debugfs", "-R", f"cat /app/data/context/{guest_file}", str(disk)],
                stderr=subprocess.DEVNULL,
            )
            if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                raise ValueError(f"template context differs: {guest_file}")
        embedded = {key: value for key, value in source.items() if key != "events"}
        embedded["runtime"] = original["runtime"]
        embedded["runtime_image_id"] = original["runtime_image_id"]
        source["runtime"] = original["runtime"]
        saved = stage / "embedded.json"
        save(saved, embedded)
        instructions = ["rm /results-replay/manifest.json",
                        f"write {saved} /results-replay/manifest.json"]
        if "high-non-API" in row["session"]:
            interpreter = Path(row["inputs"]["fixed_interpreter.py"]["path"])
            instructions += ["rm /app/fixed_interpreter.py",
                             f"write {interpreter} /app/fixed_interpreter.py"]
        commands = stage / "debugfs.commands"
        commands.write_text("\n".join(instructions) + "\n")
        subprocess.run(["debugfs", "-w", "-f", str(commands), str(disk)],
                       capture_output=True, check=True)
        if json.loads(read_disk(disk, "manifest.json")) != embedded:
            raise ValueError("embedded DABStep descriptor failed verification")
        compressed = stage / "disk.ext4.zst"
        subprocess.run(["zstd", "-q", "-1", str(disk), "-o", str(compressed)], check=True)
        subprocess.run(["zstd", "-qt", str(compressed)], check=True)
        save(manifest_path, source)
        compressed.replace(packed)
    return {"path": str(packed.resolve()), "sha256": sha256(packed), "bytes": packed.stat().st_size}


def build_tau2_disks(rows: list[dict], repo: dict, docker: list[str], output: Path) -> dict:
    """Build the pinned simulator and use its response validator before exporting disks."""
    image = f"results-replay/tau2:{repo['commit'][:12]}"
    subprocess.run([*docker, "build", "-f", str(ROOT / "Dockerfile.tau2-replay"),
                    "-t", image, repo["path"]], check=True)
    script = ROOT.parent / "scripts/prepare_tau2_replay_disks.py"
    argv = [sys.executable, str(script), "--image", image,
            "--source", str(CATALOG), "--output", str(output),
            "--results", str(RESULTS), "--jobs", "6"]
    for row in rows:
        argv += ["--run", Path(row["session"]).parent.name]
    subprocess.run(argv, check=True)
    inventory = json.loads((output / "inventory.json").read_text())
    return {row["session"]: {"status": row["status"],
                              **({"reason": row["reason"]} if "reason" in row else {}),
                              **({"mismatches": row["mismatches"]} if "mismatches" in row else {}),
                              "image": image}
            for row in inventory if row["session"] in {item["session"] for item in rows}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results-environment-preparation")
    parser.add_argument("--source-cache", type=Path, help="reuse these six Git checkouts")
    parser.add_argument("--offline", action="store_true", help="use cached commits without contacting GitHub")
    parser.add_argument("--session", action="append", help="prepare only exact catalog session IDs; repeatable")
    parser.add_argument("--workload", action="append", choices=sorted(REPOS))
    parser.add_argument("--build-data-disks", action="store_true", help="build one ext4 source-data disk per selected workload")
    parser.add_argument("--pull-images", action="store_true", help="pull recorded OCI images and record immutable local image IDs")
    parser.add_argument("--build-mini-disks", action="store_true", help="build bootable mini-swe-agent disks from recorded instance images")
    parser.add_argument("--mini-disk-output", type=Path, default=ROOT / "results-replay-disks-fetched-mini")
    parser.add_argument("--build-dabstep-disks", action="store_true", help="build DABStep disks from a verified runtime template")
    parser.add_argument("--dabstep-template", type=Path, default=ROOT / "results-replay-disks-dabstep/DABstep/25tasks-5.6-luna-high-API/output/traces/1274.trace.jsonl/disk.ext4.zst")
    parser.add_argument("--dabstep-disk-output", type=Path, default=ROOT / "results-replay-disks-fetched-dabstep")
    parser.add_argument("--build-tau2-disks", action="store_true", help="build pinned tau2 simulator, validate tools, and export verified disks")
    parser.add_argument("--tau2-disk-output", type=Path, default=ROOT / "results-replay-disks-fetched-tau2")
    parser.add_argument("--replay-report", type=Path, action="append",
                        help="ingest a passing test_replay.py --microvm report as runtime evidence")
    parser.add_argument("--spare-mib", type=int, default=256)
    args = parser.parse_args()
    if args.spare_mib < 64:
        parser.error("spare-mib must be at least 64")
    inventory = json.loads((CATALOG / "inventory.json").read_text())
    selected = set(args.session or [])
    unknown = selected - {row["session"] for row in inventory}
    if unknown:
        parser.error("unknown sessions: " + ", ".join(sorted(unknown)))
    targets = [row for row in inventory if (not selected or row["session"] in selected)
               and (not args.workload or row["workload"] in args.workload)]
    if not targets:
        parser.error("no sessions selected")
    cache = (args.source_cache or args.output / "sources").resolve()
    repos = {name: fetch_repo(name, cache, args.offline) for name in sorted({row["workload"] for row in targets})}
    with (RESULTS / "tau2-bench/luna-6-high/sessions.csv").open(newline="") as stream:
        tau_tasks = {row["run_id"]: row["task"] for row in csv.DictReader(stream)}
    enterprise = json.loads((ROOT / "results-enterprise-mappings/verified-configs.json").read_text())
    trials = json.loads((RESULTS / "terminal-bench/luna-6-high/manifest.json").read_text())["trials"]
    terminal = {item["directory"]: item for item in trials}
    sessions = []
    for row in targets:
        try:
            prepared = inspect_session(row, repos, tau_tasks, enterprise, terminal)
        except (OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile) as exc:
            prepared = {"session": row["session"], "workload": row["workload"],
                        "source_inputs_resolved": False, "source_verified": False,
                        "runtime_ready": False, "blockers": [str(exc)]}
        sessions.append(prepared)
        if "trace_id" in prepared:
            save(args.output / "sessions" / row["workload"] / f"{prepared['trace_id']}.json", prepared)
    images = {}
    built_mini_disks = {}
    built_dabstep_disks = {}
    tau2_disks = {}
    if args.pull_images or args.build_mini_disks or args.build_tau2_disks:
        try:
            docker = docker_command()
        except RuntimeError as exc:
            parser.error(str(exc))
    if args.pull_images or args.build_mini_disks:
        image_list = ({image for row in sessions for image in row.get("required_images", [])}
                      if args.pull_images else
                      {image for row in sessions if row["workload"] == "mini-swe-agent"
                       for image in row.get("required_images", [])})
        for image in sorted(image_list):
            try:
                images[image] = pull_image(docker, image)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                images[image] = {"error": str(exc)}
            save(args.output / "images.json", images)
    if args.build_mini_disks:
        sys.path.insert(0, str(ROOT.parent / "scripts"))
        groups = {}
        for row in sessions:
            if row["workload"] == "mini-swe-agent" and "trace_id" in row:
                image = row["inputs"]["recorded_environment"]["image"]
                groups.setdefault(image, []).append(row)
        for image, rows in groups.items():
            if "error" in images.get(image, {}):
                built_mini_disks.update({row["session"]: {"error": images[image]["error"]} for row in rows})
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(build_mini_image_group, rows, docker, args.mini_disk_output,
                                  args.spare_mib): image for image, rows in groups.items()
                       if "error" not in images.get(image, {})}
            for future in as_completed(futures):
                built_mini_disks.update(future.result())
                save(args.output / "built-mini-disks.json", built_mini_disks)
    if args.build_dabstep_disks:
        sys.path.insert(0, str(ROOT.parent / "scripts"))
        if not args.dabstep_template.is_file():
            parser.error(f"DABStep template disk missing: {args.dabstep_template}")
        for row in sessions:
            if row["workload"] != "DABstep" or "trace_id" not in row:
                continue
            try:
                built_dabstep_disks[row["session"]] = build_dabstep_disk(
                    row, args.dabstep_template, args.dabstep_disk_output)
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                built_dabstep_disks[row["session"]] = {"error": str(exc)}
            save(args.output / "built-dabstep-disks.json", built_dabstep_disks)
    if args.build_tau2_disks:
        subset = [row for row in sessions if row["workload"] == "tau2-bench" and "trace_id" in row]
        if subset:
            try:
                tau2_disks = build_tau2_disks(subset, repos["tau2-bench"], docker, args.tau2_disk_output)
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                tau2_disks = {row["session"]: {"status": "build-failed", "reason": str(exc)} for row in subset}
            save(args.output / "built-tau2-disks.json", tau2_disks)
    previous_report = args.output / "report.json"
    if previous_report.is_file():
        previous = json.loads(previous_report.read_text())
        disks = {name: disk for name, disk in previous.get("source_data_disks", {}).items()
                 if Path(disk["path"]).is_file()}
    else:
        disks = {}
    if args.build_data_disks:
        for name in repos:
            subset = [row for row in sessions if row["workload"] == name and "trace_id" in row]
            disks[name] = build_data_disk(name, Path(repos[name]["path"]), subset, args.output / "data-disks", args.spare_mib)
    replay_evidence = {}
    local_replay_evidence = {}
    for path in args.replay_report or []:
        evidence = json.loads(path.read_text())
        if evidence.get("mode") != "microvm":
            parser.error(f"not a microVM replay report: {path}")
        for item in evidence.get("sessions", []):
            if item.get("status") != "passed":
                continue
            disk = Path(item.get("disk", ""))
            if not disk.is_file() or tuple(disk.parent.parts[-len(Path(item["session"]).parts):]) != Path(item["session"]).parts:
                parser.error(f"passing replay has no matching session disk: {item['session']}")
            source = evidence.get("inference_source", "local-recorded-test")
            if source in ("serving-endpoint", "external-local-test", "remote-server"):
                replay_evidence[item["session"]] = str(path.resolve())
            elif source == "local-recorded-test":
                local_replay_evidence[item["session"]] = str(path.resolve())
            else:
                parser.error(f"unknown inference source in {path}: {source}")
    for row in sessions:
        if row["session"] in local_replay_evidence:
            row["local_replay_passed"] = True
            row["local_replay_evidence"] = local_replay_evidence[row["session"]]
        if row["session"] in replay_evidence:
            row["runtime_ready"] = True
            row["replay_evidence"] = replay_evidence[row["session"]]
        if "trace_id" in row:
            save(args.output / "sessions" / row["workload"] / f"{row['trace_id']}.json", row)
    report = {"created_utc": datetime.now(timezone.utc).isoformat(), "repositories": repos,
              "sessions": sessions, "source_data_disks": disks, "images": images,
              "built_mini_disks": built_mini_disks,
              "built_dabstep_disks": built_dabstep_disks,
              "built_tau2_disks": tau2_disks,
              "replay_evidence": replay_evidence,
              "local_replay_evidence": local_replay_evidence,
              "total": len(sessions),
              "source_inputs_resolved": sum(row.get("source_inputs_resolved", False) for row in sessions),
              "source_verified": sum(row.get("source_verified", False) for row in sessions),
              "local_replay_passed": sum(row.get("local_replay_passed", False) for row in sessions),
              "runtime_ready": sum(row.get("runtime_ready", False) for row in sessions)}
    save(args.output / "report.json", report)
    fetch_setup_dir = args.output / "fetch-setup"
    subprocess.run([sys.executable, str(ROOT / "generate_microvm_fetch_setup.py"),
                    "--report", str((args.output / "report.json").resolve()),
                    "--output", str(fetch_setup_dir.resolve()),
                    "--images", str((args.output / "images.json").resolve())], check=True)
    print(f"Prepared {len(sessions)} session descriptors; source inputs resolved: "
          f"{report['source_inputs_resolved']}; source matches verified: {report['source_verified']}; "
          f"local replay tests passed: {report['local_replay_passed']}; "
          f"served-endpoint replays proven: {report['runtime_ready']}")
    print(args.output / "report.json")
    return 0 if report["runtime_ready"] == len(sessions) else 1


if __name__ == "__main__":
    raise SystemExit(main())
