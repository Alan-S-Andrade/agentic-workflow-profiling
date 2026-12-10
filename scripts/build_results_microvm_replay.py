#!/usr/bin/env python3
"""Normalize result traces and bake self-contained Cloud Hypervisor root disks."""
import argparse
import hashlib
import json
import math
import re
import shlex
import shutil
import subprocess
from collections import defaultdict, deque
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
GUEST = Path(__file__).with_name("results_microvm_guest.py")
LAYOUTS = {
    "DABstep": "*.trace.jsonl",
    "mini-swe-agent": "*.trace.jsonl",
    "harvey-labs": "transcript.jsonl",
    "tau2-bench": "tools.jsonl",
    "EnterpriseOps-Gym": "*.jsonl",
    "terminal-bench": "terminal_commands.jsonl",
}
REQUIREMENTS = {
    "DABstep": "Stateful recorded smolagents interpreter and hash-matched data/context",
    "mini-swe-agent": "Original SWE-bench image, /testbed checkout, and offline HTTP fixtures where needed",
    "harvey-labs": "Lab sandbox, original documents and workspace tools",
    "tau2-bench": "Matching simulator version and seeded task state",
    "EnterpriseOps-Gym": "Original service implementations and seeded per-session databases",
    "terminal-bench": "Task image, persistent terminal and any task-local Compose services",
}
NETWORK = re.compile(r"https?://|\b(?:urlopen|curl|wget|pip install|apt-get|git clone)\b")


def rows(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def inference(step, seconds, phase="agent", recording=None):
    seconds = float(seconds)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"invalid inference duration at step {step}: {seconds}")
    return {"step": step, "kind": "inference", "seconds": seconds, "phase": phase,
            "recording": recording}


def tool(step, name, arguments):
    return {"step": step, "kind": "tool", "name": name, "arguments": arguments}


def events(workload, path):
    if workload == "tau2-bench":
        combined = [
            inference(row["step"], row["elapsed_seconds"], row["phase"], row.get("response"))
            for row in rows(path.with_name("inference.jsonl"))
        ]
        combined.extend(
            {**tool(row["step"], row["call"]["name"], row["call"]["arguments"]),
             "recorded_cpu_seconds": row["cpu_seconds"],
             "recorded_elapsed_seconds": row["elapsed_seconds"]}
            for row in rows(path)
        )
        yield from sorted(combined, key=lambda event: (event["step"] is None, event["step"]))
        return
    if workload == "terminal-bench":
        recordings = defaultdict(deque)
        for row in rows(path.with_name("inference.jsonl")):
            recordings[row["turn"]].append(row)
        combined = [
            inference(row["turn"], row["seconds"], recording=(
                recordings[row["turn"]].popleft() if recordings[row["turn"]] else None))
            for row in rows(path.with_name("timing.jsonl"))
            if row["kind"] == "llm_seconds"
        ]
        combined.extend(tool(row["turn"], "terminal", {
            "keystrokes": row["keystrokes"], "min_wait_seconds": row["min_wait_seconds"],
        }) for row in rows(path))
        yield from sorted(combined, key=lambda event: event["step"])
        return
    if workload == "mini-swe-agent":
        trajectory = path.with_name(path.name.removesuffix(".trace.jsonl") + ".traj.json")
        replies = iter(message for message in json.loads(trajectory.read_text())["messages"]
                       if message["role"] == "assistant")
    for row in rows(path):
        if row.get("event") == "llm_call":
            recording = next(replies) if workload == "mini-swe-agent" else row.get("response")
            yield inference(row["step"], row["duration_s"], recording=recording)
        elif row.get("event") == "tool_call":
            if workload == "DABstep":
                action = tool(row["step"], "python_interpreter", {"code": row["code"]})
            else:
                action = tool(row["step"], "bash", row["action"])
            yield {**action, "recorded_elapsed_seconds": row["duration_s"]}
        elif row.get("role") == "assistant":
            yield inference(row["turn"], row["elapsed_seconds"], recording=row.get("message", row))
        elif row.get("role") == "tool":
            yield {**tool(row["turn"], row.get("tool_name") or row["name"], row["arguments"]),
                   "recorded_elapsed_seconds": row["elapsed_seconds"]}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def make_disk(image, manifest_path, disk, spare_mib, docker, prepare_root=None):
    """Export a local OCI image as a bootable ext4 root disk."""
    if disk.exists():
        raise FileExistsError(disk)
    image_info = json.loads(subprocess.check_output(
        [*docker, "image", "inspect", image], text=True,
    ))[0]
    image_id = image_info["Id"]
    busybox = shutil.which("busybox")
    if not busybox:
        raise ValueError("install busybox-static as in setup_microvm_scale_client.sh")
    with TemporaryDirectory(dir=disk.parent) as temporary:
        stage = Path(temporary)
        root = stage / "root"
        root.mkdir()
        container = subprocess.check_output(
            [*docker, "create", "--entrypoint", "/bin/true", image_id], text=True,
        ).strip()
        try:
            with subprocess.Popen([*docker, "export", container], stdout=subprocess.PIPE) as export:
                extracted = subprocess.run(
                    ["sudo", "tar", "-xpf", "-", "-C", str(root)], stdin=export.stdout,
                    check=False,
                )
                export.stdout.close()
                if export.wait() or extracted.returncode:
                    raise RuntimeError(f"could not export {image}")
            if prepare_root is not None:
                prepare_root(root)
            replay_dir = root / "results-replay"
            if replay_dir.exists() or replay_dir.is_symlink():
                raise ValueError(f"{image} already contains the reserved /results-replay path")
            manifest = json.loads(manifest_path.read_text())
            del manifest["events"]
            manifest["runtime_image_id"] = image_id
            config = manifest["runtime"]
            image_env = dict(variable.split("=", 1) for variable in image_info["Config"].get("Env") or [])
            config["env"] = {**image_env, **config.get("env", {})}
            embedded = stage / "manifest.json"
            write_json(embedded, manifest)
            python = config.get("python", "/usr/bin/python3")
            init = stage / "init"
            init.write_text(
                "#!/bin/sh\n"
                "mount -t proc proc /proc\n"
                "mount -t sysfs sysfs /sys\n"
                "mount -t devtmpfs devtmpfs /dev\n"
                "mkdir -p /dev/pts /dev/shm /run\n"
                "mount -t devpts devpts /dev/pts\n"
                "mount -t tmpfs -o mode=1777,size=64m tmpfs /dev/shm\n"
                "if command -v ip >/dev/null; then ip link set lo up; fi\n"
                f"{shlex.quote(python)} /results-replay/guest.py\n"
                "sync\n"
                "echo 1 > /proc/sys/kernel/sysrq\n"
                # SysRq queues shutdown in the kernel. PID 1 must stay alive.
                "echo o > /proc/sysrq-trigger\n"
                "while :; do sleep 60; done\n"
            )
            for source, target, mode in ((GUEST, "guest.py", "0644"),
                                         (embedded, "manifest.json", "0644"),
                                         (init, "init", "0755"),
                                         (Path(busybox), "busybox", "0755")):
                subprocess.run(["sudo", "install", "-D", "-m", mode, str(source),
                                str(replay_dir / target)], check=True)
            required = [python]
            if config.get("adapter"):
                required.append(config["adapter"][0])
            for executable in required:
                subprocess.run(["sudo", "chroot", str(root), "/bin/sh", "-c",
                                'test -x "$1"', "sh", executable], check=True)
            size = int(subprocess.check_output(["sudo", "du", "-sk", str(root)]).split()[0])
            staging_disk = stage / "disk.ext4"
            with staging_disk.open("wb") as stream:
                stream.truncate((size + spare_mib * 1024) * 1024)
            subprocess.run(["sudo", "mkfs.ext4", "-F", "-q", "-d", str(root),
                            str(staging_disk)], check=True)
            staging_disk.rename(disk)
        finally:
            try:
                subprocess.run([*docker, "rm", "-v", container], check=True, stdout=subprocess.DEVNULL)
            finally:
                subprocess.run(["sudo", "find", str(root), "-depth", "-delete"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path, default=ROOT / "traces/results-replay")
    parser.add_argument("--fixtures", type=Path, help="JSON mapping session IDs to prepared runtime images")
    parser.add_argument("--build", action="store_true", help="export local images and build ext4 disks")
    parser.add_argument("--sudo-docker", action="store_true", help="access the Docker daemon with sudo")
    parser.add_argument("--workload", action="append", choices=LAYOUTS,
                        help="include only this workload, repeatable")
    parser.add_argument("--session", action="append", help="select an exact session ID, repeatable")
    parser.add_argument("--spare-mib", type=int, default=1024)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.results.resolve()):
        parser.error("--output must be outside --results")
    if args.output.exists():
        parser.error("use a fresh output directory")
    if args.spare_mib < 128:
        parser.error("--spare-mib must be at least 128")
    fixtures = json.loads(args.fixtures.read_text()) if args.fixtures else {}
    manifests = []
    for workload, pattern in LAYOUTS.items():
        if args.workload and workload not in args.workload:
            continue
        paths = sorted((args.results / workload).rglob(pattern))
        if not paths:
            parser.error(f"no traces found for {workload}")
        for path in paths:
            source = path.relative_to(args.results)
            session = str(source)
            actions = list(events(workload, path))
            if not actions:
                parser.error(f"empty replay: {source}")
            runtime = fixtures.get(session)
            needs_adapter = workload != "mini-swe-agent"
            if workload == "mini-swe-agent":
                environment = next(row for row in rows(path) if row.get("event") == "run_start")
                environment = environment["info"]["config"]["environment"]
                commands = [action["arguments"]["command"] for action in actions if action["kind"] == "tool"]
                network_disabled = "--network=none" in environment.get("run_args", [])
                needs_adapter = not network_disabled and any(NETWORK.search(command) for command in commands)
                if not runtime and not needs_adapter:
                    runtime = {}
                if isinstance(runtime, dict):
                    runtime = {"image": environment["image"],
                               "workdir": environment.get("cwd", "/testbed"),
                               **runtime,
                               "env": {**environment.get("env", {}), **runtime.get("env", {})}}
            if runtime is not None and (not isinstance(runtime, dict) or not runtime.get("image")):
                parser.error(f"{session} requires an image in its fixture")
            if runtime and needs_adapter and not runtime.get("adapter"):
                parser.error(f"{session} requires a stateful tool adapter")
            if runtime and runtime.get("adapter"):
                adapter = runtime["adapter"]
                if (not isinstance(adapter, list) or not all(isinstance(arg, str) for arg in adapter)
                        or not Path(adapter[0]).is_absolute()):
                    parser.error(f"{session} requires an adapter command array with an absolute executable")
            digest = hashlib.sha256(json.dumps(actions, sort_keys=True).encode()).hexdigest()
            manifests.append({"session": session, "workload": workload, "source": session,
                              "requirements": REQUIREMENTS[workload], "runtime": runtime,
                              "trace_id": digest, "events": actions})
    relevant_fixtures = (key for key in fixtures
                         if not args.workload or key.split("/", 1)[0] in args.workload)
    unknown = set(relevant_fixtures) - {manifest["session"] for manifest in manifests}
    if unknown:
        parser.error(f"unknown fixture session IDs: {', '.join(sorted(unknown))}")
    if args.session:
        unknown_sessions = set(args.session) - {manifest["session"] for manifest in manifests}
        if unknown_sessions:
            parser.error(f"unknown session IDs: {', '.join(sorted(unknown_sessions))}")
        manifests = [manifest for manifest in manifests if manifest["session"] in args.session]
    inventory = []
    docker_available = shutil.which("docker")
    docker = ["sudo", "-n", "docker"] if args.sudo_docker else ["docker"]
    for manifest in manifests:
        session = manifest["session"]
        folder = args.output / session
        folder.mkdir(parents=True)
        manifest_path = folder / "manifest.json"
        write_json(manifest_path, manifest)
        runtime = manifest["runtime"]
        status = "needs-fixture" if not runtime else "configured"
        if args.build and runtime:
            if not docker_available:
                status = "docker-unavailable"
            else:
                try:
                    make_disk(runtime["image"], manifest_path, folder / "disk.ext4", args.spare_mib, docker)
                except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                    status = "build-failed"
                    print(f"{session}: {exc}")
                else:
                    status = "built"
        inventory.append({"session": session, "workload": manifest["workload"],
                          "manifest": str(manifest_path.relative_to(args.output)),
                          "status": status, "requirements": manifest["requirements"]})
    write_json(args.output / "inventory.json", inventory)
    for status in sorted({row["status"] for row in inventory}):
        print(f"{status}: {sum(row['status'] == status for row in inventory)}")
    if args.build and any(row["status"] != "built" for row in inventory):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
