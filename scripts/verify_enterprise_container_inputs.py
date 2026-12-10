#!/usr/bin/env python3
"""Audit EnterpriseOps published task seeds, recorded task identity, and OCI images."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

from prepare_remaining_container_inputs import SERVER_DOMAINS, trace_rows
from run_results_container_replay import write_json

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = tuple(SERVER_DOMAINS.values())


def get_json(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=40) as stream:
        return json.load(stream), stream.headers


def tasks(domain):
    output = []
    offset = 0
    while True:
        query = urlencode({"dataset": "ServiceNow-AI/EnterpriseOps-Gym", "config": "oracle",
                           "split": domain, "offset": offset, "length": 100})
        data, _ = get_json("https://datasets-server.huggingface.co/rows?" + query)
        output.extend(row["row"] for row in data["rows"])
        offset += len(data["rows"])
        if offset >= data["num_rows_total"]:
            return output
        if not data["rows"]:
            raise ValueError(f"empty task page in {domain}")


def image(domain):
    repository = f"shivakrishnareddyma225/enterpriseops-gym-mcp-{domain}"
    reference = repository + ":latest"
    local = subprocess.run(["sudo", "-n", "docker", "image", "inspect", reference],
                           text=True, capture_output=True, timeout=30)
    result = {"reference": reference, "local": local.returncode == 0}
    if not local.returncode:
        result["local_image_id"] = json.loads(local.stdout)[0]["Id"]
    try:
        query = urlencode({"service": "registry.docker.io", "scope": f"repository:{repository}:pull"})
        auth, _ = get_json("https://auth.docker.io/token?" + query)
        headers = {"Authorization": "Bearer " + auth["token"], "Accept": ",".join((
            "application/vnd.docker.distribution.manifest.v2+json",
            "application/vnd.docker.distribution.manifest.list.v2+json",
            "application/vnd.oci.image.manifest.v1+json", "application/vnd.oci.image.index.v1+json"))}
        base = f"https://registry-1.docker.io/v2/{repository}/manifests/"
        manifest, response_headers = get_json(base + "latest", headers)
        if "manifests" in manifest:
            entry = next(row for row in manifest["manifests"] if
                         row.get("platform", {}).get("architecture") == "amd64" and
                         row["platform"].get("os") == "linux")
            manifest, response_headers = get_json(base + entry["digest"], headers)
        digest = response_headers.get("Docker-Content-Digest")
        if not digest:
            raise ValueError("registry did not return a manifest digest")
        result.update(remote_available=True, pinned_reference=repository + "@" + digest,
                      compressed_bytes=sum(row["size"] for row in manifest["layers"]),
                      layers=manifest["layers"])
    except Exception as exc:
        result.update(remote_available=False, error=str(exc))
    return domain, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "traces/container-fixtures/EnterpriseOps-Gym")
    parser.add_argument("--archive", type=Path, default=ROOT /
                        "traces/results-environment-preparation/sources/EnterpriseOps-Gym/gym_dbs.zip")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    domains = (*DOMAINS, "hybrid")
    with ThreadPoolExecutor(max_workers=8) as pool:
        published = [task for group in pool.map(tasks, domains) for task in group]
    write_json(args.output / "published-tasks.json", published)
    seeds = {}
    task_checks = {}
    all_ids = {task["task_id"] for task in published}
    with ZipFile(args.archive) as archive:
        for name in archive.namelist():
            if name.endswith(".sql"):
                data = archive.read(name)
                seeds[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                               "domain": name.split("/")[1], "utf8": True}
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    seeds[name]["utf8"] = False
        corrupt = archive.testzip()
        for task in published:
            config = json.loads(task["gym_servers_config"])
            missing = [service["seed_database_file"] for service in config
                       if service["seed_database_file"] not in seeds]
            task_checks[task["task_id"]] = {
                "domain": task["domain"], "missing_seeds": missing,
                "services": config, "all_seeds_present": not missing,
            }

    sessions = {}
    for path in sorted((ROOT / "results/EnterpriseOps-Gym").rglob("*.jsonl")):
        session = str(path.relative_to(ROOT / "results"))
        records = list(trace_rows(path))
        text = path.read_text()
        exact = sorted(task_id for task_id in all_ids if task_id in text)
        services = sorted({row["response"]["gym_server"] for row in records if row.get("role") == "tool"})
        sessions[session] = {"recorded_services": services, "recorded_tools": sum(
            row.get("role") == "tool" for row in records), "explicit_task_ids": exact,
            "status": "task-identity-present" if len(exact) == 1 else "needs-task-identity"}
    with ThreadPoolExecutor(max_workers=7) as pool:
        images = dict(pool.map(image, DOMAINS))
    layers = {layer["digest"]: layer["size"] for row in images.values() for layer in row.get("layers", [])}
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": "ServiceNow-AI/EnterpriseOps-Gym", "configuration": "oracle",
        "archive_sha256": hashlib.sha256(args.archive.read_bytes()).hexdigest(),
        "archive_integrity": "passed" if corrupt is None else corrupt,
        "seed_files": seeds, "task_seeds": task_checks, "recorded_sessions": sessions, "images": images,
        "summary": {
            "published_tasks": len(published), "seed_files": len(seeds),
            "seed_files_by_domain": dict(Counter(row["domain"] for row in seeds.values())),
            "tasks_with_all_seeds_present": sum(row["all_seeds_present"] for row in task_checks.values()),
            "tasks_with_missing_seeds": sum(not row["all_seeds_present"] for row in task_checks.values()),
            "recorded_sessions": len(sessions),
            "sessions_with_explicit_task_identity": sum(len(row["explicit_task_ids"]) == 1 for row in sessions.values()),
            "images_local": sum(row["local"] for row in images.values()),
            "images_available_remotely": sum(row["remote_available"] for row in images.values()),
            "distinct_compressed_layer_bytes": sum(layers.values()),
        },
    }
    write_json(args.output / "seed-image-verification.json", report)
    print(json.dumps(report["summary"], indent=2))
    return int(corrupt is not None or any(not row["remote_available"] for row in images.values()))


if __name__ == "__main__":
    raise SystemExit(main())
