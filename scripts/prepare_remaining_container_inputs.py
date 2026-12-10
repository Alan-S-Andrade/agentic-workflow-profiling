#!/usr/bin/env python3
"""Inventory recorded SWE-bench images and EnterpriseOps routes and seed evidence."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile

from run_results_container_replay import docker, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "traces"
SERVER_DOMAINS = {
    "gym-teams-mcp": "teams", "sn-csm-server": "csm", "gym-email-mcp": "email",
    "gym-itsm-mcp": "itsm", "gym-calendar": "calendar", "sn-hr-internal": "hr",
    "gym-google-drive-mcp": "drive",
}
IDENTIFIERS = re.compile(rb"(?i)\b(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{32})\b")


def trace_rows(path):
    with path.open() as source:
        for line in source:
            if line.strip():
                yield json.loads(line)


def mini_swe(rows, results, output):
    sessions = {}
    images = {}
    for row in rows:
        name = row["session"]
        start = next(record for record in trace_rows(results / name) if record.get("event") == "run_start")
        environment = start["info"]["config"]["environment"]
        image = environment["image"]
        if image not in images:
            present = docker("image", "inspect", "--format", "{{.Id}}", image, check=False)
            images[image] = present.stdout.strip() if present.returncode == 0 else None
        sessions[name] = {"image": image, "image_local": bool(images[image]),
                          "needs_offline_http_fixture": row["status"] == "needs-fixture"}
    (output / "images.txt").write_text("\n".join(sorted(images)) + "\n")
    write_json(output / "container-preparation.json", {"images": images, "sessions": sessions})
    print(f"mini-swe-agent: {sum(bool(v) for v in images.values())}/{len(images)} images local; "
          f"{sum(v['needs_offline_http_fixture'] for v in sessions.values())} sessions need offline fixtures")


def enterprise(rows, results, output, archive, verified_mapping, runner_image):
    indexed = defaultdict(set)
    with ZipFile(archive) as seeds:
        for name in seeds.namelist():
            if name.endswith(".sql"):
                domain = name.split("/")[1]
                for token in set(IDENTIFIERS.findall(seeds.read(name).lower())):
                    indexed[token].add((domain, name))

    sessions = {}
    for row in rows:
        session = row["session"]
        paths = defaultdict(set)
        routes = []
        for event in trace_rows(results / session):
            if event.get("role") != "tool":
                continue
            server = event["response"]["gym_server"]
            payload = json.dumps([event["arguments"], event["response"]["result"]]).encode()
            paths[server].update(IDENTIFIERS.findall(payload.lower()))
            routes.append({"tool": event["name"], "service": server})
        candidates = {}
        for server, tokens in paths.items():
            allowed = {SERVER_DOMAINS[server], "hybrid"}
            scores = Counter(path for token in tokens for domain, path in indexed.get(token, ())
                             if domain in allowed)
            candidates[server] = [{"archive_member": path, "matching_ids": score}
                                  for path, score in scores.most_common()]
        sessions[session] = {"status": "needs-verified-seed-and-context", "routes": routes,
                             "unverified_seed_candidates": candidates}
    write_json(output / "container-preparation.json", {
        "seed_archive": str(archive.resolve()),
        "seed_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "sessions": sessions,
    })
    evidenced = sum(any(row["unverified_seed_candidates"].values()) for row in sessions.values())
    print(f"EnterpriseOps-Gym: {len(sessions)} trace routes indexed; {evidenced} sessions with seed candidates")
    if verified_mapping:
        make_enterprise_fixtures(output, archive, sessions, read_json(verified_mapping), runner_image)


def make_enterprise_fixtures(output, archive, sessions, verified, runner_image):
    adapter = ROOT / "scripts/results_enterprise_container_adapter.py"
    fixtures = {}
    unknown = set(verified) - sessions.keys()
    if unknown:
        raise ValueError(f"verified map contains unknown EnterpriseOps sessions: {sorted(unknown)}")
    configs = output / "sessions"
    seed_dir = output / "seeds"
    configs.mkdir(exist_ok=True)
    seed_dir.mkdir(exist_ok=True)
    with ZipFile(archive) as seeds:
        for session, selected in verified.items():
            services, seed_configs, files = {}, {}, {}
            for key, spec in selected.items():
                name = spec.get("mcp_server_name", key)
                if name in services:
                    raise ValueError(f"{session}: duplicate service {name}")
                domain = SERVER_DOMAINS[name]
                member = spec["seed_database_file"]
                if not member.endswith(".sql") or member.split("/")[1] not in (domain, "hybrid"):
                    raise ValueError(f"{session}: seed member does not belong to {domain}")
                seed = seeds.read(member)
                seed_path = seed_dir / (hashlib.sha256(seed).hexdigest() + ".sql")
                if not seed_path.is_file():
                    seed_path.write_bytes(seed)
                relative_seed = str(seed_path.relative_to(output))
                files[f"/enterprise-replay/{relative_seed}"] = relative_seed
                headers = {f"x-{key.lower().removeprefix('x-').replace('_', '-')}": str(value)
                           for key, value in spec["context"].items()}
                seed_configs[name] = {"seed": relative_seed, "headers": headers}
                port = 8003 if domain == "calendar" else 8005
                services[name] = {
                    "image": spec.get("image", f"shivakrishnareddyma225/enterpriseops-gym-mcp-{domain}:latest"),
                    "healthcheck": {"test": ["CMD", "python3", "-c",
                                            "import urllib.request; "
                                            f"urllib.request.urlopen('http://127.0.0.1:{port}/openapi.json', timeout=2)"],
                                    "interval": "2s", "timeout": "3s", "retries": 18},
                }
            routes = sessions[session]["routes"]
            if not services or {route["service"] for route in routes} - services.keys():
                raise ValueError(f"{session}: verified service set does not cover the recorded trace")
            directory = configs / hashlib.sha256(session.encode()).hexdigest()[:16]
            directory.mkdir(exist_ok=True)
            plan = directory / "services.json"
            config = directory / "config.json"
            write_json(plan, {"services": services})
            write_json(config, {"services": seed_configs, "routes": routes})
            python = "/usr/local/bin/python3"
            fixtures[session] = {"image": runner_image, "python": python, "workdir": "/",
                                 "adapter": [python, "/enterprise-replay/adapter.py"],
                                 "service_plan": str(plan.relative_to(output)),
                                 "files": {**files, "/enterprise-replay/adapter.py": str(adapter),
                                           "/enterprise-replay/config.json": str(config.relative_to(output))}}
    write_json(output / "fixtures.json", fixtures)
    print(f"EnterpriseOps-Gym: {len(fixtures)}/{len(sessions)} fixtures from verified mappings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=TRACES / "results-inference-catalog")
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path, default=TRACES / "container-fixtures")
    parser.add_argument("--enterprise-archive", type=Path,
                        default=TRACES / "results-environment-preparation/sources/EnterpriseOps-Gym/gym_dbs.zip")
    parser.add_argument("--verified-enterprise-mapping", type=Path,
                        help="session-to-service map with original seed_database_file and context per service")
    parser.add_argument("--enterprise-runner-image", default="python:3.11-slim-bookworm")
    args = parser.parse_args()
    inventory = read_json(args.catalog / "inventory.json")
    for workload, prepare in (("mini-swe-agent", mini_swe), ("EnterpriseOps-Gym", enterprise)):
        output = args.output / workload
        output.mkdir(parents=True, exist_ok=True)
        rows = [row for row in inventory if row["workload"] == workload]
        extra = ((args.enterprise_archive, args.verified_enterprise_mapping, args.enterprise_runner_image)
                 if workload == "EnterpriseOps-Gym" else ())
        prepare(rows, args.results, output, *extra)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
