#!/usr/bin/env python3
"""Generate immutable per-session fetch/setup plans from the preparation report.

The output keeps workload files out of the common guest image. Each session gets
a JSON manifest and a shell script that materializes its pinned Git checkout,
copies any exact task/context files available in the preparation report, and
pulls the OCI images required by that session.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def quote(value: object) -> str:
    return shlex.quote(str(value))


def session_manifest(row: dict, images: dict) -> dict:
    repo = row.get("repository", {})
    inputs = row.get("inputs", {})
    artifacts = []
    if row.get("workload") == "DABstep":
        artifacts.extend({**item, "repo_path": f"files/{Path(item['guest_path']).name}"}
                         for item in inputs.get("context_files", []))
    if row.get("workload") == "harvey-labs" and inputs.get("task"):
        artifacts.append({"guest_path": f"tasks/{inputs['task_path']}/task.json",
                          "repo_path": f"tasks/{inputs['task_path']}/task.json", **inputs["task"]})
    if row.get("workload") == "EnterpriseOps-Gym" and inputs.get("seed_archive"):
        artifacts.append({"guest_path": "gym_dbs.zip", "repo_path": "gym_dbs.zip",
                          **inputs["seed_archive"]})
    if row.get("workload") == "terminal-bench" and inputs.get("task_differences"):
        artifacts.append({"guest_path": f"recorded-tasks/{Path(inputs['recorded_task_path']).name}",
                          "repo_path": None,
                          "source_path": inputs["recorded_task_path"],
                          "recorded_task_digest": inputs["recorded_task_digest"]})
    required_images = []
    for image in row.get("required_images", []):
        record = images.get(image, {})
        required_images.append({"reference": image,
                                "image_id": record.get("image_id"),
                                "repo_digests": record.get("repo_digests", [])})
    resolved_by_setup = {
        "recorded SWE-bench OCI image must be pulled and inspected; GitHub source alone is insufficient",
        "Harvey sandbox image and tool adapter must be built and checked against recorded results",
        "task image, terminal adapter, and any Compose services must be started in the guest",
    }
    return {
        "schema_version": 1,
        "session": row["session"],
        "trace_id": row.get("trace_id"),
        "workload": row["workload"],
        "repository": {"url": repo.get("url"), "commit": repo.get("commit")},
        "guest_paths": {"workspace": "/work/source", "session": "/work/session"},
        "trace": row.get("trace"),
        "inputs": inputs,
        "artifacts": artifacts,
        "images": required_images,
        "blockers": [item for item in row.get("blockers", []) if item not in resolved_by_setup],
        "inference": {"mode": "results-inference-endpoint", "trace_id": row.get("trace_id")},
    }


def setup_script(manifest: dict) -> str:
    repo = manifest["repository"]
    lines = [
        "#!/bin/sh", "set -eu",
        "# Generated from this session's pinned fetch manifest.",
        "ROOT=${MICROVM_SESSION_ROOT:-/work}",
        "mkdir -p \"$ROOT/source\" \"$ROOT/session\"",
    ]
    if repo.get("url") and repo.get("commit"):
        lines += [
            "if [ ! -d \"$ROOT/source/.git\" ]; then",
            f"  git clone --depth 1 --filter=blob:none --no-checkout {quote(repo['url'])} \"$ROOT/source\"",
            "fi",
            f"git -C \"$ROOT/source\" fetch --depth 1 origin {quote(repo['commit'])}",
            f"git -C \"$ROOT/source\" checkout --detach {quote(repo['commit'])}",
        ]
    for artifact in manifest["artifacts"]:
        if artifact.get("repo_path"):
            source = '"$ROOT/source/"' + quote(artifact["repo_path"])
            target = '"$ROOT/session/"' + quote(artifact["guest_path"])
            lines += [f"mkdir -p \"$(dirname {target})\"",
                      f"cp {source} {target}"]
            if artifact.get("sha256"):
                lines.append(f"printf '%s  %s\\n' {quote(artifact['sha256'])} {target} | sha256sum -c -")
    if manifest["workload"] == "EnterpriseOps-Gym" and manifest["inputs"].get("services"):
        lines.append("unzip -oq \"$ROOT/session/gym_dbs.zip\" -d \"$ROOT/session/gym_dbs\"")
    if manifest["images"] and manifest["workload"] != "harvey-labs":
        lines += [
            "mkdir -p /var/run",
            "dockerd --host=unix:///var/run/docker.sock --storage-driver=overlay2 "
            "--iptables=false --bridge=none "
            "> \"$ROOT/session/dockerd.log\" 2>&1 &",
            "i=0; until docker info >/dev/null 2>\"$ROOT/session/docker-info-error\"; do",
            "  i=$((i + 1)); [ \"$i\" -lt 20 ] || { cat \"$ROOT/session/docker-info-error\"; cat \"$ROOT/session/dockerd.log\"; exit 1; }",
            "  sleep 1",
            "done",
        ]
    if manifest["workload"] in ("DABstep", "tau2-bench", "terminal-bench") and not manifest["images"]:
        lines += [
            "mkdir -p /var/run",
            "dockerd --host=unix:///var/run/docker.sock --storage-driver=overlay2 "
            "--iptables=false --bridge=none "
            "> \"$ROOT/session/dockerd.log\" 2>&1 &",
            "i=0; until docker info >/dev/null 2>\"$ROOT/session/docker-info-error\"; do",
            "  i=$((i + 1)); [ \"$i\" -lt 20 ] || { cat \"$ROOT/session/docker-info-error\"; cat \"$ROOT/session/dockerd.log\"; exit 1; }",
            "  sleep 1",
            "done",
        ]
    if manifest["workload"] == "DABstep":
        lines += [
            "docker build --network host -f \"$ROOT/source/sandbox.dockerfile\" -t results-replay/dabstep-sandbox:guest \"$ROOT/source\"",
            "cat > \"$ROOT/session/Dockerfile.adapter\" <<'DABSTEP_DOCKERFILE'",
            "FROM results-replay/dabstep-sandbox:guest",
            "RUN uv pip install smolagents==1.3.0 numpy soundfile",
            "DABSTEP_DOCKERFILE",
            "docker build --network host -f \"$ROOT/session/Dockerfile.adapter\" -t results-replay/dabstep-adapter:guest \"$ROOT/session\"",
            "python3 - <<'PY_DABSTEP'",
            "import json",
            "p='/results-replay/container-runtime.json'",
            "cmd=['docker','run','--rm','-i','--network','none','-w','/app',",
            " '-v','/work/session/data/context:/app/data/context:ro',",
            " '-v','/results-replay/dabstep-adapter.py:/app/adapter.py:ro',",
            " '-v','/results-replay/fixed_interpreter.py:/app/fixed_interpreter.py:ro',",
            " '-v','/results-replay/smolagents_v1_26_0_executor.py:/app/smolagents_v1_26_0_executor.py:ro',",
            " 'results-replay/dabstep-adapter:guest','python','/app/adapter.py']",
            "open(p,'w').write(json.dumps({'command':cmd}))",
            "PY_DABSTEP",
        ]
    if manifest["workload"] == "tau2-bench":
        lines += [
            "docker build --network host -f /results-replay/Dockerfile.tau2-replay -t results-replay/tau2:guest \"$ROOT/source\"",
            "python3 - <<'PY_TAU2'",
            "import json",
            "m=json.load(open('/results-replay/fetch-manifest.json'))",
            "open('/work/session/replay-task.json','w').write(json.dumps({",
            " 'domain':m['inputs']['domain'],'task':m['inputs']['task']}))",
            "cmd=['docker','run','--rm','-i','--network','none',",
            " '-v','/work/session/replay-task.json:/app/replay-task.json:ro',",
            " '-v','/results-replay/tau2-adapter.py:/app/replay-adapter.py:ro',",
            " 'results-replay/tau2:guest','python3','/app/replay-adapter.py']",
            "open('/results-replay/container-runtime.json','w').write(json.dumps({'command':cmd}))",
            "PY_TAU2",
        ]
    if manifest["workload"] == "terminal-bench":
        task = manifest["inputs"]["task"]
        lines += [
            f"TASK={quote(task)}",
            "TASK_DIR=\"$ROOT/source/tasks/$TASK\"",
            "if [ -f /results-replay/recorded-task.tar ]; then",
            "  mkdir -p \"$ROOT/session/recorded-task\"",
            "  tar -xf /results-replay/recorded-task.tar -C \"$ROOT/session/recorded-task\"",
            "  TASK_DIR=\"$ROOT/session/recorded-task\"",
            "fi",
        ]
        if manifest["inputs"].get("compose"):
            lines += [
                "DEBIAN_FRONTEND=noninteractive apt-get update",
                "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose",
                "python3 -m pip install --no-cache-dir pyyaml",
                "cp -a \"$TASK_DIR\" \"$ROOT/session/compose-task\"",
                "TASK_DIR=\"$ROOT/session/compose-task\"",
                "python3 - \"$TASK_DIR/environment/docker-compose.yaml\" <<'PY_COMPOSE'",
                "import sys,yaml",
                "path=sys.argv[1]",
                "with open(path) as stream: plan=yaml.safe_load(stream)",
                "names=list(plan['services'])",
                "main=plan['services']['main']",
                "if 'image' not in main and 'build' not in main:",
                " main['build']={'context':'.','dockerfile':'Dockerfile'}",
                "main.setdefault('command','sleep infinity')",
                "for service in plan['services'].values():",
                " service.pop('ports',None)",
                " service.pop('networks',None)",
                " service['network_mode']='host'",
                " service['extra_hosts']=[f'{name}:127.0.0.1' for name in names]",
                " if isinstance(service.get('build'),dict): service['build']['network']='host'",
                "with open(path,'w') as stream: yaml.safe_dump(plan,stream,sort_keys=False)",
                "PY_COMPOSE",
                "docker-compose -f \"$TASK_DIR/environment/docker-compose.yaml\" up -d --build",
                "docker-compose -f \"$TASK_DIR/environment/docker-compose.yaml\" "
                "ps -q main > /results-replay/terminal-container-id",
                "test -s /results-replay/terminal-container-id",
            ]
        else:
            lines.append("docker build --network host -f \"$TASK_DIR/environment/Dockerfile\" "
                         "-t results-replay/terminal-task:guest \"$TASK_DIR/environment\"")
    if manifest["workload"] == "harvey-labs":
        lines += [
            "apt-get update",
            "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends podman",
            "python3 -m venv /work/harvey-venv",
            "/work/harvey-venv/bin/pip install -e \"$ROOT/source\"",
            "mkdir -p \"$ROOT/session/output\" \"$ROOT/session/workspace\"",
            "for scripts in \"$ROOT/source/lab_core/harness/skills/\"*/scripts; do",
            "  [ -d \"$scripts\" ] || continue",
            "  skill=$(basename \"$(dirname \"$scripts\")\")",
            "  mkdir -p \"$ROOT/session/workspace/skills/$skill\"",
            "  cp -a \"$scripts\" \"$ROOT/session/workspace/skills/$skill/\"",
            "done",
            "podman pull ghcr.io/harveyai/lab-sandbox:latest",
            "podman tag ghcr.io/harveyai/lab-sandbox:latest lab-sandbox:latest",
        ]
    for image in manifest["images"] if manifest["workload"] != "harvey-labs" else []:
        ref = image["repo_digests"][0] if image["repo_digests"] else image["reference"]
        lines.append(f"docker pull {quote(ref)}")
        if image["repo_digests"]:
            lines.append("docker image inspect " + quote(ref) + " >/dev/null")
        elif image.get("image_id"):
            lines.append(f"test \"$(docker image inspect --format '{{{{.Id}}}}' {quote(ref)})\" = {quote(image['image_id'])}")
    lines += [
        "cat > \"$ROOT/session/session.json\" <<'MICROVM_SESSION_JSON'",
        json.dumps(manifest, sort_keys=True),
        "MICROVM_SESSION_JSON",
        "echo 'Session files prepared at' \"$ROOT\"",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("results-environment-preparation/report.json"))
    parser.add_argument("--output", type=Path, default=Path("results-environment-preparation/fetch-setup"))
    parser.add_argument("--images", type=Path, help="images.json with locally resolved image IDs")
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    images = json.loads(args.images.read_text()) if args.images and args.images.is_file() else report.get("images", {})
    index = {"schema_version": 1, "shared_boot_image": "../shared-boot/disk-py312.ext4",
             "session_count": 0, "sessions": []}
    for row in report["sessions"]:
        if "trace_id" not in row:
            continue
        dest = args.output / row["workload"] / row["trace_id"]
        dest.mkdir(parents=True, exist_ok=True)
        manifest = session_manifest(row, images)
        manifest_path = dest / "fetch-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        script = dest / "setup.sh"
        script.write_text(setup_script(manifest))
        script.chmod(0o755)
        index["sessions"].append({"session": row["session"], "trace_id": row["trace_id"],
                                  "manifest": str(manifest_path), "script": str(script),
                                  "manifest_sha256": digest(manifest_path),
                                  "script_sha256": digest(script),
                                  "blockers": manifest["blockers"]})
    index["session_count"] = len(index["sessions"])
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True) + "\n")
    print(f"Generated fetch/setup plans for {index['session_count']} sessions in {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
