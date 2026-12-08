#!/usr/bin/env python3
"""Audit and execute every session in results-inference-catalog/inventory.json.

With --microvm, locate a prepared ext4 disk, boot it via Cloud Hypervisor,
request inference turns from the specified server, and compare guest tool
outputs with the raw trace. Missing disks, missing guest output, or mismatches
never count as passes. --local-recorded-inference starts a local trace server
only for isolated replay testing.
The default disk search includes results-replay-disks* in this directory.

Example: python3 test_replay.py --microvm --output replay-diagnosis.json
The command requires /dev/kvm, permission to create a TAP, a guest kernel and
initramfs, and prepared per-session disks with their original environments.

The replay command is an argument vector supplied in a JSON file, keyed by
workload. Its placeholders are {session}, {manifest}, {workdir}, and {receipt}.
The command must write a JSON receipt containing:
  {"status": "completed", "inference_calls": N, "tool_calls": N,
   "matched_tool_calls": N, "environment_verified": true}
Counts must describe calls actually made in the guest. matched_tool_calls must
count tool outputs compared with the original trace by the replay runner.

Example commands.json:
  {
    "mini-swe-agent": ["python3", "scripts/replay.py", "--manifest",
                       "{manifest}", "--result", "{receipt}"],
    "DABstep": ["python3", "scripts/replay.py", "--manifest",
                "{manifest}", "--result", "{receipt}"]
  }

The script deliberately has no built-in fake replay: a catalog entry, prepared
disk, or zero exit code alone cannot prove that its CPU tools ran.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "results-inference-catalog"
REQUIRED_RECEIPT = {"status", "inference_calls", "tool_calls",
                    "matched_tool_calls", "environment_verified"}
SCRIPTS = ROOT.parent / "scripts"


def save_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


def inspect_manifest(path: Path, session: str, workload: str) -> tuple[dict | None, list[str], Counter]:
    problems: list[str] = []
    counts: Counter = Counter()
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return None, [f"manifest unreadable: {exc}"], counts
    if not isinstance(manifest, dict):
        return None, ["manifest is not a JSON object"], counts
    if manifest.get("session") != session:
        problems.append("manifest session differs from inventory")
    if manifest.get("workload") != workload:
        problems.append("manifest workload differs from inventory")
    if not isinstance(manifest.get("trace_id"), str) or not manifest["trace_id"]:
        problems.append("trace_id missing")
    events = manifest.get("events")
    if not isinstance(events, list) or not events:
        problems.append("events missing or empty")
        return manifest, problems, counts
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            problems.append(f"event {index} is not an object")
            continue
        kind = event.get("kind")
        counts[kind] += 1
        if kind == "inference" and event.get("recording") is None:
            problems.append(f"inference event {index} has no recording")
        elif kind == "tool" and (not event.get("name") or "arguments" not in event):
            problems.append(f"tool event {index} lacks name or arguments")
        elif kind not in ("inference", "tool"):
            problems.append(f"event {index} has unknown kind {kind!r}")
    return manifest, problems, counts


def load_commands(path: Path | None) -> dict[str, list[str]]:
    if path is None:
        return {}
    commands = json.loads(path.read_text())
    if not isinstance(commands, dict) or any(
        not isinstance(value, list) or not value or not all(isinstance(arg, str) for arg in value)
        for value in commands.values()
    ):
        raise ValueError("commands file must map workload names to nonempty argument arrays")
    return commands


def run_one(command: list[str], variables: dict[str, str], timeout: float, workdir: Path,
            expected: Counter) -> tuple[str, list[str], float]:
    argv = [arg.format_map(variables) for arg in command]
    receipt_path = Path(variables["receipt"])
    started = time.monotonic()
    try:
        with (workdir / "stdout.log").open("wb") as stdout, (workdir / "stderr.log").open("wb") as stderr:
            process = subprocess.run(argv, cwd=ROOT.parent, stdout=stdout, stderr=stderr,
                                     timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return "timeout", [f"replay exceeded {timeout:g} seconds"], time.monotonic() - started
    except OSError as exc:
        return "blocked", [f"replay command could not start: {exc}"], time.monotonic() - started
    elapsed = time.monotonic() - started
    if process.returncode != 0:
        return "failed", [f"replay command exited {process.returncode}; see stderr.log"], elapsed
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, ValueError) as exc:
        return "failed", [f"completion receipt unreadable: {exc}"], elapsed
    if not isinstance(receipt, dict) or not REQUIRED_RECEIPT <= receipt.keys():
        return "failed", ["completion receipt lacks status, call counts, output matches, or environment verification"], elapsed
    problems = []
    if receipt["status"] != "completed":
        problems.append(f"guest status is {receipt['status']!r}")
    for field, kind in (("inference_calls", "inference"), ("tool_calls", "tool")):
        if type(receipt[field]) is not int or receipt[field] != expected[kind]:
            problems.append(f"{field}: guest reported {receipt[field]!r}, catalog expects {expected[kind]}")
    if type(receipt["matched_tool_calls"]) is not int or receipt["matched_tool_calls"] != expected["tool"]:
        problems.append(f"matched_tool_calls: guest reported {receipt['matched_tool_calls']!r}, catalog expects {expected['tool']}")
    if receipt["environment_verified"] is not True:
        problems.append("guest did not verify the workload environment")
    return ("failed" if problems else "passed"), problems, elapsed


def raw_tool_rows(session: str, workload: str) -> list[dict]:
    source = ROOT.parent / "results" / session
    if workload == "terminal-bench":
        source = source.with_name("transcript.jsonl")
    rows = (json.loads(line) for line in source.read_text().splitlines() if line.strip())
    if workload in ("DABstep", "mini-swe-agent"):
        return [row for row in rows if row.get("event") == "tool_call"]
    if workload in ("EnterpriseOps-Gym", "harvey-labs"):
        return [row for row in rows if row.get("role") == "tool"]
    if workload == "tau2-bench":
        return list(rows)
    if workload == "terminal-bench":
        return [row for row in rows if row.get("kind") == "terminal_result"]
    raise ValueError(f"unknown workload {workload}")


def compare_tool(workload: str, recorded: dict, observed: dict) -> str | None:
    """Return the first mismatch; never count an unobserved result as matched."""
    if workload == "DABstep":
        if "error" in recorded:
            expected = {"error": recorded["error"]["message"]}
        else:
            expected = {"output": recorded["output"], "execution_logs": recorded["execution_logs"],
                        "final": recorded["is_final_answer"]}
    elif workload == "mini-swe-agent":
        expected = {"output": recorded["output"], "returncode": int(recorded["returncode"])}
    elif workload == "harvey-labs":
        expected = {"output": recorded["result"]}
    elif workload == "tau2-bench":
        expected = {"output": recorded["response"]["content"],
                    "tool_error": recorded["response"]["error"]}
    elif workload == "EnterpriseOps-Gym":
        response = recorded["response"]["result"]
        if response.get("success") is not True:
            return "recorded service response requires an error comparator"
        output = observed.get("output")
        if not isinstance(output, dict):
            return "guest did not capture the service response"
        expected = {"result": response["result"]}
        observed = output
    elif workload == "terminal-bench":
        expected = {"output": recorded["output"], "timed_out": recorded["timed_out"]}
    else:
        return "no output comparator for workload"
    for key, value in expected.items():
        if key not in observed:
            return f"guest did not capture {key}"
        if observed[key] != value:
            actual_digest = hashlib.sha256(json.dumps(observed[key], sort_keys=True).encode()).hexdigest()[:12]
            expected_digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]
            return f"{key} differs (recorded sha256 {expected_digest}, guest sha256 {actual_digest})"
    return None


def compare_tool_operation(workload: str, recorded: dict, observed: dict) -> str | None:
    """Check that a tool ran with the recorded success/error outcome."""
    if workload == "DABstep":
        if ("error" in recorded) != ("error" in observed):
            return "tool error state differs from recording"
        if "error" not in recorded and not all(
            key in observed for key in ("output", "execution_logs", "final")
        ):
            return "guest did not capture the interpreter result"
    elif workload == "mini-swe-agent":
        guest_code = observed.get("returncode")
        if not isinstance(guest_code, int):
            return "guest did not capture the shell return code"
        if (guest_code == 0) != (int(recorded["returncode"]) == 0):
            return "shell success state differs from recording"
        if not isinstance(observed.get("output"), str):
            return "guest did not capture shell output"
    elif workload == "harvey-labs":
        if not isinstance(observed.get("output"), str):
            return "guest did not capture tool output"
    elif workload == "tau2-bench":
        if bool(observed.get("tool_error")) != bool(recorded["response"]["error"]):
            return "simulator tool error state differs from recording"
        if not isinstance(observed.get("output"), str):
            return "guest did not capture simulator response"
    elif workload == "terminal-bench":
        if observed.get("timed_out") != recorded["timed_out"]:
            return "terminal timeout state differs from recording"
        if not isinstance(observed.get("output"), str):
            return "guest did not capture terminal output"
    else:
        return "no operational comparator for workload"
    return None


def find_disk(session: str, roots: list[Path]) -> Path | None:
    for root in roots:
        for name in ("disk.ext4", "disk.ext4.zst"):
            candidate = root / session / name
            if candidate.is_file():
                return candidate.resolve()
    return None


def vm_assets(args) -> tuple[Path, Path, Path]:
    hypervisor = args.hypervisor or SCRIPTS / ".tools/cloud-hypervisor"
    kernel = args.kernel or SCRIPTS / "microvm-assets/vmlinuz"
    if not kernel.is_file():
        archive = SCRIPTS / "microvm-assets.zip"
        if not archive.is_file():
            raise FileNotFoundError(f"kernel missing: {kernel}")
        kernel = args.runs_dir / "vmlinuz"
        kernel.parent.mkdir(parents=True, exist_ok=True)
        if not kernel.is_file():
            with ZipFile(archive) as source, source.open("microvm-assets/vmlinuz") as stream:
                kernel.write_bytes(stream.read())
    initramfs = args.initramfs or Path(f"/boot/initrd.img-{os.uname().release}")
    if not initramfs.is_file():
        initramfs = Path("/boot/initrd.img")
    for path in (hypervisor, kernel, initramfs):
        if not path.is_file():
            raise FileNotFoundError(f"VM asset missing: {path}")
    return hypervisor.resolve(), kernel.resolve(), initramfs.resolve()


def inference_source(args) -> str | None:
    if not args.microvm:
        return None
    if args.local_recorded_inference:
        return "local-recorded-test"
    return "serving-endpoint"


def run_microvm(manifest: dict, counts: Counter, disk: Path, workdir: Path,
                endpoint: str, assets: tuple[Path, Path, Path], args) -> tuple[str, list[str], float]:
    started = time.monotonic()
    vm_dir = workdir / f"vm-{time.time_ns()}"
    runner = SCRIPTS / "run_results_microvm_replay.py"
    env = {**os.environ, "CLOUD_HYPERVISOR_BIN": str(assets[0]),
           "MICROVM_KERNEL": str(assets[1]), "MICROVM_INITRAMFS": str(assets[2])}
    command = [sys.executable, str(runner), str(disk), "--output", str(vm_dir),
               "--inference-endpoint", endpoint, "--timeout", str(args.timeout),
               "--cpus", str(args.cpus), "--memory-mib", str(args.memory_mib)]
    if args.process_profile:
        command.append("--process-profile")
    if args.shared_boot:
        plan = ROOT / "results-environment-preparation/fetch-setup" / manifest["workload"] / manifest["trace_id"]
        command += ["--session-manifest", str(CATALOG / next(
            item["manifest"] for item in json.loads((CATALOG / "inventory.json").read_text())
            if item["session"] == manifest["session"])),
                    "--fetch-manifest", str(plan / "fetch-manifest.json"),
                    "--setup-script", str(plan / "setup.sh")]
        command += ["--writable-mib", str(args.writable_mib)]
    try:
        with (workdir / "stdout.log").open("wb") as stdout, (workdir / "stderr.log").open("wb") as stderr:
            process = subprocess.run(command, cwd=ROOT, env=env, stdout=stdout, stderr=stderr,
                                     timeout=args.timeout + 90, check=False)
    except subprocess.TimeoutExpired:
        return "timeout", ["VM runner exceeded timeout"], time.monotonic() - started
    except OSError as exc:
        return "blocked", [f"VM runner could not start: {exc}"], time.monotonic() - started
    elapsed = time.monotonic() - started
    if process.returncode:
        return "failed", [f"VM runner exited {process.returncode}; see {vm_dir} and stderr.log"], elapsed
    problems = []
    try:
        from run_results_microvm_replay import read_disk
        embedded = json.loads(read_disk(vm_dir / "disk.ext4", "manifest.json"))
        summary = json.loads((vm_dir / "summary.json").read_text())
        timings = [json.loads(line) for line in (vm_dir / "timings.jsonl").read_text().splitlines()]
        recorded = raw_tool_rows(manifest["session"], manifest["workload"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return "failed", [f"VM evidence unreadable: {exc}"], elapsed
    runtime_identity_verified = (embedded.get("session") == manifest["session"]
                                 and embedded.get("trace_id") == manifest["trace_id"]
                                 and isinstance(embedded.get("runtime_image_id"), str)
                                 and embedded["runtime_image_id"].startswith("sha256:")
                                 and summary.get("session") == manifest["session"])
    if not runtime_identity_verified:
        problems.append("disk image identity or guest session does not match the catalog")
    if summary.get("status") != "completed":
        problems.append(f"guest status is {summary.get('status')!r}")
    calls = [row for row in timings if row.get("kind") in ("inference", "tool")]
    expected = [(event["kind"], event["step"]) for event in manifest["events"]]
    actual = [(row["kind"], row.get("step")) for row in calls]
    if actual != expected:
        problems.append("guest call order or step IDs differ from catalog")
    guest_tools = [row for row in calls if row["kind"] == "tool"]
    comparator = compare_tool_operation if args.operational_only else compare_tool
    matched = 0
    raw_count_valid = True
    if manifest["workload"] == "terminal-bench":
        # Harbor records each keystroke action, then captures one terminal
        # result per model turn. Some turns contain several actions; final
        # turns may contain no actions and repeat the last capture.
        by_turn = defaultdict(list)
        for outcome in guest_tools:
            by_turn[outcome["turn"]].append(outcome)
        recorded_by_turn = {source["turn"]: source for source in recorded
                            if source["turn"] in by_turn}
        if set(recorded_by_turn) != set(by_turn):
            problems.append("raw trace is missing terminal results for tool turns")
            raw_count_valid = False
        prefix = "New Terminal Output:\n"
        for turn, outcomes in by_turn.items():
            source = recorded_by_turn.get(turn)
            if source is None:
                continue
            output = prefix + "".join(str(item.get("output", "")).removeprefix(prefix)
                                      for item in outcomes)
            observed = {"output": output,
                        "timed_out": any(item.get("timed_out", False) for item in outcomes)}
            mismatch = comparator(manifest["workload"], source, observed)
            if mismatch:
                problems.append(f"turn {turn}: {mismatch}")
            else:
                matched += len(outcomes)
    else:
        if len(recorded) != counts["tool"]:
            problems.append(f"raw trace has {len(recorded)} tool results, catalog expects {counts['tool']}")
            raw_count_valid = False
        for index, (source, outcome) in enumerate(zip(recorded, guest_tools)):
            try:
                mismatch = comparator(manifest["workload"], source, outcome)
            except (KeyError, ValueError, TypeError) as exc:
                mismatch = f"comparison unavailable: {exc}"
            if mismatch:
                problems.append(f"tool {index}: {mismatch}")
            else:
                matched += 1
    environment_verified = (runtime_identity_verified and matched == counts["tool"]
                            and raw_count_valid and actual == expected)
    receipt = {"status": summary.get("status"), "inference_calls": sum(r["kind"] == "inference" for r in calls),
               "tool_calls": len(guest_tools), "matched_tool_calls": matched,
               "comparison_mode": "operational" if args.operational_only else "exact_output",
               "environment_verified": environment_verified, "disk": str(disk), "vm_dir": str(vm_dir)}
    save_json(workdir / "receipt.json", receipt)
    if receipt["inference_calls"] != counts["inference"] or receipt["tool_calls"] != counts["tool"]:
        problems.append("guest call counts differ from catalog")
    if matched != counts["tool"]:
        problems.append(f"matched {matched} of {counts['tool']} tool outputs")
    return ("failed" if problems else "passed"), problems[:25], elapsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commands", type=Path, help="JSON workload-to-replay-command mapping")
    mode.add_argument("--microvm", action="store_true", help="boot prepared Cloud Hypervisor disks and compare guest tool results")
    parser.add_argument("--output", type=Path, default=ROOT / "replay-diagnosis.json")
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "replay-diagnosis-runs")
    parser.add_argument("--timeout", type=float, default=600, help="seconds per trace")
    parser.add_argument("--workload", action="append", help="limit execution to a workload; repeatable")
    parser.add_argument("--session", action="append", help="limit execution to an exact session ID; repeatable")
    parser.add_argument("--disk-root", type=Path, action="append", help="search this prepared disk catalog; repeatable")
    parser.add_argument("--shared-boot", type=Path, help="reuse this ext4 image with session setup inside the guest")
    parser.add_argument("--writable-mib", type=int, default=16384,
                        help="private sparse guest capacity when --shared-boot is used")
    parser.add_argument("--discard-vm-disks", action="store_true",
                        help="remove each private shared-boot disk after collecting logs and results")
    parser.add_argument("--operational-only", action="store_true",
                        help="check setup, call order, and tool success/error state without bytewise output comparison")
    parser.add_argument("--process-profile", action="store_true",
                        help="collect guest process launches and CPU during replay tool calls")
    inference = parser.add_mutually_exclusive_group()
    inference.add_argument("--inference-endpoint",
                           help="remote trace server URL ending in /v1/inference")
    inference.add_argument("--local-recorded-inference", action="store_true",
                           help="test only: serve recorded inference from the local catalog")
    parser.add_argument("--kernel", type=Path)
    parser.add_argument("--initramfs", type=Path)
    parser.add_argument("--hypervisor", type=Path)
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=2048)
    args = parser.parse_args()
    if min(args.timeout, args.cpus, args.memory_mib) <= 0:
        parser.error("timeout, cpus, and memory-mib must be positive")
    if args.microvm and not (args.inference_endpoint or args.local_recorded_inference):
        parser.error("--microvm requires --inference-endpoint or --local-recorded-inference")
    if not args.microvm and (args.inference_endpoint or args.local_recorded_inference):
        parser.error("inference server options require --microvm")
    if args.operational_only and not args.microvm:
        parser.error("--operational-only requires --microvm")
    if args.process_profile and not (args.microvm and args.shared_boot):
        parser.error("--process-profile requires --microvm and --shared-boot")
    try:
        inventory = json.loads((CATALOG / "inventory.json").read_text())
        commands = load_commands(args.commands)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not isinstance(inventory, list):
        parser.error("catalog inventory is not an array")
    selected = set(args.workload or [])
    sessions = set(args.session or [])
    if sessions - {item["session"] for item in inventory}:
        parser.error("unknown session: " + ", ".join(sorted(sessions - {item["session"] for item in inventory})))
    selected_items = [item for item in inventory if (not selected or item["workload"] in selected)
                      and (not sessions or item["session"] in sessions)]
    server = None
    if args.microvm:
        try:
            sys.path.insert(0, str(SCRIPTS))
            assets = vm_assets(args)
            if args.local_recorded_inference:
                from serve_results_microvm_inference import InferenceServer
                server = InferenceServer(("127.0.0.1", 0),
                                         [CATALOG / item["manifest"] for item in selected_items])
                threading.Thread(target=server.serve_forever, daemon=True).start()
                endpoint = f"http://127.0.0.1:{server.server_port}/v1/inference"
            else:
                endpoint = args.inference_endpoint
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f"microvm setup failed: {exc}")
    disk_roots = args.disk_root or sorted(ROOT.glob("results-replay-disks*"))
    rows = []
    for item in selected_items:
        if not isinstance(item, dict) or not all(key in item for key in ("session", "workload", "manifest")):
            parser.error("catalog inventory has a malformed entry")
        session, workload = item["session"], item["workload"]
        manifest_path = CATALOG / item["manifest"]
        manifest, problems, counts = inspect_manifest(manifest_path, session, workload)
        row = {"session": session, "workload": workload, "catalog_status": item.get("status"),
               "manifest": str(manifest_path), "expected_inference_calls": counts["inference"],
               "expected_tool_calls": counts["tool"], "status": "blocked", "diagnosis": problems.copy()}
        if problems:
            row["status"] = "invalid_manifest"
        elif args.microvm:
            disk = args.shared_boot if args.shared_boot else find_disk(session, disk_roots)
            if disk is None:
                row["diagnosis"].append("no prepared ext4 disk found for this session")
            else:
                workdir = args.runs_dir / workload / manifest["trace_id"]
                workdir.mkdir(parents=True, exist_ok=True)
                row["status"], row["diagnosis"], row["elapsed_seconds"] = run_microvm(
                    manifest, counts, disk, workdir, endpoint, assets, args)
                row["run_dir"] = str(workdir.resolve())
                row["disk"] = str(disk)
                if args.process_profile:
                    profiles = list(workdir.glob("vm-*/process-profile.json"))
                    row["process_profile"] = str(max(profiles, key=lambda path: path.stat().st_mtime)) if profiles else ""
                if args.discard_vm_disks and args.shared_boot:
                    for private_disk in workdir.glob("vm-*/disk.ext4"):
                        private_disk.unlink()
                    row["private_disk_retained"] = False
        elif workload not in commands:
            row["diagnosis"].append("no replay command configured for this workload")
        else:
            # Stable per-session directory, with a fresh receipt for every attempt.
            identifier = manifest["trace_id"]
            workdir = args.runs_dir / workload / identifier
            workdir.mkdir(parents=True, exist_ok=True)
            receipt_path = workdir / "receipt.json"
            receipt_path.unlink(missing_ok=True)
            variables = {"session": session, "manifest": str(manifest_path.resolve()),
                         "workdir": str(workdir.resolve()), "receipt": str(receipt_path.resolve())}
            row["status"], row["diagnosis"], row["elapsed_seconds"] = run_one(
                commands[workload], variables, args.timeout, workdir, counts)
            row["run_dir"] = str(workdir.resolve())
        rows.append(row)
        if args.microvm:
            save_json(args.output, {
                "mode": "microvm", "in_progress": True,
                "comparison_mode": "operational" if args.operational_only else "exact_output",
                "total": len(selected_items), "completed": len(rows),
                "status_counts": dict(Counter(item["status"] for item in rows)),
                "sessions": rows,
            })
            print(f"[{len(rows)}/{len(selected_items)}] {session}: {row['status']}", flush=True)
    if server:
        server.shutdown()
        server.server_close()
    totals = Counter(row["status"] for row in rows)
    by_workload = defaultdict(Counter)
    for row in rows:
        by_workload[row["workload"]][row["status"]] += 1
    report = {"host": {"platform": sys.platform, "machine": os.uname().machine},
              "catalog": str((CATALOG / "inventory.json").resolve()),
              "commands": str(args.commands.resolve()) if args.commands else None,
              "mode": "microvm" if args.microvm else "commands" if args.commands else "audit",
              "inference_source": inference_source(args),
              "comparison_mode": "operational" if args.operational_only else "exact_output",
              "total": len(rows), "status_counts": dict(totals),
              "by_workload": {key: dict(value) for key, value in sorted(by_workload.items())},
              "all_replays_proven": bool(rows) and totals == {"passed": len(rows)},
              "sessions": rows}
    save_json(args.output, report)
    print(f"Audited {len(rows)} traces on {sys.platform}/{os.uname().machine}")
    for workload, statuses in sorted(by_workload.items()):
        print(f"  {workload}: " + ", ".join(f"{key}={value}" for key, value in sorted(statuses.items())))
    print(f"All replays proven: {report['all_replays_proven']}")
    print(f"Per-trace diagnosis: {args.output.resolve()}")
    return 0 if report["all_replays_proven"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
