#!/usr/bin/env python3
"""Replay distinct sessions from one results workload in local Docker containers."""
import argparse
import ipaddress
import json
import math
import os
import posixpath
import random
import signal
import subprocess
import threading
import time
import uuid
from collections import Counter, deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from results_container_memory import sample
from serve_results_microvm_inference import InferenceServer

ROOT = Path(__file__).resolve().parent
DOCKER = ["docker", "--host", os.environ.get('RESULTS_DOCKER_HOST', "unix:///var/run/docker.sock")]
DOCKER_TIMEOUT = 60
INPUT = "/results-container"
OUTPUT = "/results-container-output"
GATE = INPUT + "/start-gate"
EXIT_ERRORS = (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError)


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def docker(*args, check=True):
    result = subprocess.run([*DOCKER, *map(str, args)], text=True, capture_output=True, timeout=DOCKER_TIMEOUT)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or f"docker {args[0]} exited {result.returncode}")
    return result.stdout.strip() if check else result


def mount(source, target):
    if any(char in str(source) + target for char in ',\"\n\r'):
        raise ValueError(f"unsupported comma, quote or newline in bind mount path: {source} -> {target}")
    return ["--mount", f"type=bind,src={source},dst={target},readonly"]


def load_sessions(args):
    fixtures = read_json(args.fixtures) if args.fixtures else {}
    sessions = {}
    selected = set(args.session or ())
    for row in read_json(args.catalog / "inventory.json"):
        session = row["session"]
        if (args.workload != "mixed" and row["workload"] != args.workload) or (selected and session not in selected):
            continue
        source = args.catalog / row["manifest"]
        manifest = read_json(source)
        if manifest["session"] != session or manifest["workload"] != row["workload"]:
            raise ValueError(f"catalog and manifest disagree: {source}")
        if session in sessions:
            raise ValueError(f"duplicate session: {session}")
        runtime = fixtures.get(session, manifest.get("runtime"))
        sessions[session] = (source, manifest, runtime)
    if selected - sessions.keys():
        raise ValueError(f"sessions absent from {args.workload}: {', '.join(sorted(selected - sessions.keys()))}")
    if not sessions:
        raise ValueError(f"no sessions for {args.workload}")
    return sessions


def prepare_runtime(runtime, fixtures_path, images):
    if not isinstance(runtime, dict) or not runtime.get("image"):
        raise ValueError("no OCI runtime fixture")
    image = runtime["image"]
    if image not in images:
        images[image] = docker("image", "inspect", "--format", "{{.Id}}", image)
    python = runtime.get("python", "/usr/bin/python3")
    adapter = runtime.get("adapter")
    if not posixpath.isabs(python):
        raise ValueError("runtime python must be an absolute path")
    if adapter is not None and (not isinstance(adapter, list) or not adapter
                                or not all(isinstance(arg, str) for arg in adapter)
                                or not posixpath.isabs(adapter[0])):
        raise ValueError("adapter must be a command array with an absolute executable")
    mounts = []
    base = fixtures_path.parent if fixtures_path else Path.cwd()
    for target, source in runtime.get("files", {}).items():
        if (not posixpath.isabs(target) or target != posixpath.normpath(target) or target.startswith("//")
                or any(target == path or target.startswith(path + "/") or path.startswith(target + "/")
                       for path in (INPUT, OUTPUT, "/proc", "/sys", "/dev", "/run", "/var/run"))
                or target == "/"):
            raise ValueError(f"invalid fixture mount destination: {target}")
        source = (base / source).resolve(strict=True)
        if not (source.is_file() or source.is_dir()):
            raise ValueError(f"fixture input must be a regular file or directory: {source}")
        mounts.extend(mount(source, target))
    return images[image], python, {key: value for key, value in runtime.items()
                                   if key in ("adapter", "env", "workdir")}, mounts


def prepare_services(runtime, fixtures_path, images):
    source = runtime.get("service_plan")
    if not source:
        return {}
    base = fixtures_path.parent if fixtures_path else Path.cwd()
    services = read_json((base / source).resolve(strict=True))["services"]
    if not isinstance(services, dict) or not services or "main" in services:
        raise ValueError("service plan must define sidecars only")
    for name, service in services.items():
        if set(service.get("networks", {})) - {"default"} or any(
            service.get(key) for key in ("network_mode", "ports", "privileged", "build", "container_name",
                                         "pid", "ipc", "links", "external_links", "devices", "volumes",
                                         "volumes_from", "cap_add", "develop", "provider", "include",
                                         "secrets", "configs", "extends")
        ):
            raise ValueError(f"{name}: sidecars need a private default network and self-contained images")
        image = service["image"]
        if image not in images:
            images[image] = docker("image", "inspect", "--format", "{{.Id}}", image)
        service["image"] = images[image]
        service["pull_policy"] = "never"
    return services


def service_subnets(count):
    routes = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "show", "table", "all"]))
    used = [ipaddress.IPv4Network(row["dst"], strict=False)
            for row in routes if row.get("dst") not in (None, "default")]
    choices = [network for network in ipaddress.IPv4Network("10.253.0.0/16").subnets(new_prefix=28)
               if all(not network.overlaps(route) for route in used)]
    if len(choices) < count:
        raise ValueError("insufficient unused private subnets for replay service networks")
    return iter(choices[:count])


@dataclass
class Session:
    name: str
    manifest: dict
    target: Path
    image: str
    python: str
    mounts: list
    seed: int
    launch_gap: float
    services: dict = field(default_factory=dict)
    service_ids: list = field(default_factory=list)
    service_plan: Path = None
    service_subnet: str = None
    container_id: str = ""
    started: float = 0
    samples: int = 0
    peak_pss_bytes: int = 0
    peak_rss_bytes: int = 0
    removed: bool = False

    def compose(self, *args):
        return docker("compose", "--project-name", self.name, "--file", self.service_plan, *args)

    def start_services(self):
        plan = self.target / "services.json"
        network = {"internal": True, "ipam": {"config": [{"subnet": self.service_subnet}]}}
        write_json(plan, {"services": self.services, "networks": {"default": network}})
        self.service_plan = plan
        self.compose("up", "--detach", "--no-build", "--wait", "--wait-timeout", "45")
        self.service_ids = self.compose("ps", "--quiet").split()
        if len(self.service_ids) != len(self.services):
            raise RuntimeError("unexpected number of running service containers")

    def launch(self, network, endpoint, user_wait, gate):
        self.target.mkdir()
        if self.services:
            self.start_services()
        descriptor = self.target / "manifest.json"
        write_json(descriptor, self.manifest)
        self.container_id = docker(
            "create", "--name", self.name, "--network", network, "--init", "--user", "0",
            *(['--no-healthcheck'] if self.manifest.get('disable_periodic_healthchecks') else []),
            *(['--log-driver', self.manifest['log_driver'], '--log-opt', 'max-size=10m',
               '--log-opt', 'max-file=2'] if self.manifest.get('log_driver') else []),
            "--label", "results.replay=container",
            *mount(ROOT / "results_container_guest.py", INPUT + "/entry.py"),
            *mount(ROOT / "results_microvm_guest.py", INPUT + "/guest.py"),
            *mount(descriptor, INPUT + "/manifest.json"), *self.mounts,
            *(mount(gate, GATE) if gate else []),
            "--entrypoint", self.python, self.image, "-B", INPUT + "/entry.py",
            INPUT + "/manifest.json", endpoint, self.seed, int(user_wait),
            *([GATE + "/release"] if gate else []),
        )
        if self.services:
            docker("network", "connect", self.name + "_default", self.container_id)
        docker("start", self.container_id)
        self.started = time.monotonic()

    def collect(self, status, reason=None):
        result = {"session": self.manifest["session"], "trace_id": self.manifest["trace_id"],
                  "workload": self.manifest["workload"],
                  "output": self.target.name, "image_id": self.image, "seed": self.seed,
                  "samples": self.samples, "peak_pss_bytes": self.peak_pss_bytes if self.samples else None,
                  "peak_rss_bytes": self.peak_rss_bytes if self.samples else None,
                  "returncode": status}
        if 'recorded_session' in self.manifest:
            result['recorded_session'] = self.manifest['recorded_session']
        if reason:
            result["error"] = reason
        if self.service_ids:
            result["service_containers"] = len(self.service_ids)
        if self.container_id:
            logs = docker("logs", self.container_id, check=False)
            (self.target / "container.log").write_text(logs.stdout + logs.stderr)
            for filename in ("summary.json", "timings.jsonl"):
                docker("cp", f"{self.container_id}:{OUTPUT}/{filename}", self.target / filename, check=False)
        summary = self.target / "summary.json"
        if status == 0 and not reason:
            if not summary.is_file() or summary.is_symlink():
                result["error"] = "missing container replay summary"
            elif read_json(summary).get("status") != "completed":
                result["error"] = "container replay did not complete"
            elif not (self.target / "timings.jsonl").is_file():
                result["error"] = "missing container timings"
            elif not self.samples:
                result["error"] = "no readable process memory samples"
        return result


def remove_container(session):
    if session.removed:
        return
    result = docker("rm", "-fv", session.name, check=False)
    if result.returncode and "No such container" not in result.stderr:
        raise RuntimeError(result.stderr.strip() or f"could not remove {session.name}")
    if session.service_plan:
        session.compose("down", "--volumes", "--remove-orphans", "--timeout", "2")
    session.removed = True


def remove_network(network):
    docker("network", "rm", network)


def inference_endpoint(stack, network, sources, supplied):
    if supplied:
        return supplied
    info, = json.loads(docker("network", "inspect", network))
    gateway = next(config["Gateway"] for config in info["IPAM"]["Config"] if ":" not in config["Gateway"])
    server = stack.enter_context(InferenceServer((gateway, 0), sources))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return f"http://{gateway}:{server.server_port}/v1/inference"


def record_full_cohort(report, record):
    if not record["complete"] or len(record["containers"]) != len(report["selected_sessions"]):
        return
    totals = record["totals_of_readable_containers"]
    memory_totals = {**totals, "private_resident_bytes": totals["private_clean_bytes"] + totals["private_dirty_bytes"],
                     "shared_resident_bytes": totals["shared_clean_bytes"] + totals["shared_dirty_bytes"]}
    snapshot = {"elapsed_seconds": record["elapsed_seconds"], "scan_seconds": record["scan_seconds"],
                "containers": len(record["containers"]), "process_memory": memory_totals}
    full = report.setdefault("full_cohort", {"complete_memory_samples": 0, "complete_page_samples": 0})
    full["complete_memory_samples"] += 1
    if totals["rss_bytes"] > full.get("peak_rss", {}).get("process_memory", {}).get("rss_bytes", -1):
        full["peak_rss"] = snapshot

    physical = record.get("physical_pages", {})
    if not physical.get("complete"):
        return
    pages = {key: value for key, value in physical.items() if key != "complete"}
    size = report["page_size_bytes"]
    memory = {key.removesuffix("_pages") + "_bytes": value * size for key, value in pages.items()
              if key.endswith("_pages")}
    memory["extra_container_page_reference_bytes"] = pages["extra_container_page_references"] * size
    physical_snapshot = {**snapshot, "physical_pages": pages, "physical_bytes": memory}
    if "workload_sharing" in record:
        physical_snapshot["workload_sharing"] = record["workload_sharing"]
    physical_snapshot["host_dram_occupied_fraction"] = record["host_dram_occupied_fraction"]
    if "page_attribution" in record:
        physical_snapshot["mapping_origins"] = [
            {**origin, **{field.removesuffix("_pages") + "_bytes": origin[field] * size
                          for field in ("unique_pages", "single_container_pages", "cross_container_shared_pages")},
             "cross_container_shared_with_same_mapping_bytes": origin["cross_container_shared_with_same_mapping"] * size}
            for origin in record["page_attribution"]
        ]
        for key in ("shared_page_kernel_flags", "shared_page_kernel_flags_error"):
            if key in record:
                physical_snapshot[key] = record[key]
    full["complete_page_samples"] += 1
    if totals["rss_bytes"] > full.get("peak_rss_with_pages", {}).get("process_memory", {}).get("rss_bytes", -1):
        full["peak_rss_with_pages"] = physical_snapshot
    previous = full.get("peak_shared_physical_pages", {}).get("physical_pages", {})
    if pages["cross_container_shared_pages"] > previous.get("cross_container_shared_pages", -1):
        full["peak_shared_physical_pages"] = physical_snapshot
    full["last_complete_page_sample"] = physical_snapshot


def sample_frozen(active, ids, stream, elapsed, report, page_sampler):
    began = time.monotonic()
    try:
        docker('pause', *ids, check=False)
        states = {row['Id']: row['State'] for row in json.loads(docker('inspect', *ids))}
        if any(state['Running'] and not state.get('Paused') for state in states.values()):
            raise RuntimeError('could not freeze every running cohort container')
        sample_batch(active, states, stream, elapsed, report, page_sampler)
        return states
    finally:
        inspected = json.loads(docker('inspect', *ids))
        paused = [row['Id'] for row in inspected if row['State'].get('Paused')]
        if paused:
            docker('unpause', *paused)
        report.setdefault('page_scan_pauses', []).append(dict(
            elapsed_seconds=elapsed, duration_seconds=time.monotonic() - began))


def sample_batch(active, states, stream, elapsed, report, page_sampler):
    started = time.monotonic()
    totals = Counter()
    rows = []
    complete = True
    pages_complete = True
    cohort = page_sampler() if page_sampler else None
    workloads = {}
    mixed = len({session.manifest["workload"] for session in active}) > 1
    for session in active:
        state = states[session.container_id]
        if not state["Running"]:
            continue
        pages = page_sampler() if page_sampler else None
        try:
            metrics = sample(state["Pid"], session.container_id, pages)
            for service_id in session.service_ids:
                service = states[service_id]
                if not service["Running"]:
                    raise ValueError(f"service container {service_id[:12]} exited")
                service_metrics = sample(service["Pid"], service_id, pages)
                for key, value in service_metrics.items():
                    if key == "errors":
                        metrics[key].extend(value)
                    else:
                        metrics[key] = metrics.get(key, 0) + value
        except (OSError, ValueError) as exc:
            metrics = {"errors": [str(exc)], "processes": 0}
        usable = metrics["processes"] > 0 and not metrics["errors"]
        complete &= usable
        container_pages = {}
        if cohort is not None:
            pages_complete &= usable and not metrics.get("vanished_processes")
            if usable:
                container_pages["unique_mapped_pages"] = cohort.add_container(pages)
                if mixed:
                    workload = session.manifest["workload"]
                    if workload not in workloads:
                        workloads[workload] = page_sampler()
                    workloads[workload].add_container(pages)
        if usable:
            session.samples += 1
            session.peak_pss_bytes = max(session.peak_pss_bytes, metrics["pss_bytes"])
            session.peak_rss_bytes = max(session.peak_rss_bytes, metrics["rss_bytes"])
            totals.update({key: value for key, value in metrics.items() if isinstance(value, int)})
        rows.append({"session": session.manifest["session"], "workload": session.manifest["workload"],
                     **metrics, **container_pages,
                     **({"service_containers": len(session.service_ids)} if session.service_ids else {})})
    if rows:
        report["peak_observed_containers"] = max(report["peak_observed_containers"], len(rows))
        if complete:
            peaks = report["simultaneous_peaks"]
            for metric in ("pss_bytes", "rss_bytes"):
                peaks[metric] = max(peaks.get(metric, 0), totals[metric])
        record = {"elapsed_seconds": elapsed, "complete": complete,
                  "totals_of_readable_containers": totals, "containers": rows}
        host = {}
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, _, value = line.partition(':')
            if key in ('MemTotal', 'MemAvailable', 'SwapFree'):
                host[key] = int(value.split()[0]) * 1024
        record['host_memory_bytes'] = host
        record['host_dram_occupied_fraction'] = 1 - host['MemAvailable'] / host['MemTotal']
        report['peak_host_dram_occupied_fraction'] = max(
            report.get('peak_host_dram_occupied_fraction', 0), record['host_dram_occupied_fraction'])
        if cohort is not None:
            counts = cohort.counts()
            counts["extra_container_page_references"] = (
                sum(row.get("unique_mapped_pages", 0) for row in rows) - counts["unique_mapped_pages"]
            )
            record["physical_pages"] = {"complete": pages_complete, **counts}
            record['page_scan_mode'] = 'frozen' if any(state.get('Paused') for state in states.values()) else 'live'
            if len(workloads) > 1 and pages_complete:
                from results_container_pages import workload_sharing
                record["workload_sharing"] = workload_sharing(workloads)
            if cohort.mappings is not None and pages_complete:
                record["page_attribution"] = cohort.attribution()
                try:
                    record["shared_page_kernel_flags"] = cohort.shared_page_flags()
                except OSError as exc:
                    record["shared_page_kernel_flags_error"] = str(exc)
            if pages_complete:
                peaks = report["physical_page_peaks"]
                for key, value in counts.items():
                    peaks[key] = max(peaks.get(key, 0), value)
                report["peak_page_sample_containers"] = max(report["peak_page_sample_containers"], len(rows))
        record["scan_seconds"] = time.monotonic() - started
        record_full_cohort(report, record)
        stream.write(json.dumps(record) + "\n")


def run(args, sessions):
    storage, cgroup = docker("info", "--format", "{{.Driver}} {{.CgroupVersion}}").split(maxsplit=1)
    if storage not in ("overlay2", "overlayfs") or cgroup != "2":
        raise ValueError(f"requires Docker overlay2/overlayfs and cgroup v2; got {storage}, {cgroup}")
    page_sampler = None
    if args.page_sharing_seconds is not None:
        try:
            from results_container_pages import PAGE_SIZE, PhysicalPages, require_pagemap
        except ImportError as exc:
            raise ValueError("physical page sampling requires NumPy in the host sampler's Python") from exc
        require_pagemap()
        def page_sampler():
            return PhysicalPages(attribute=args.page_attribution)
    images = {}
    rng = random.Random(args.seed)
    order = sorted(sessions)
    rng.shuffle(order)
    order.reverse()
    network = "results-replay-" + uuid.uuid4().hex[:12]
    pending = deque()
    for index, session in enumerate(order, 1):
        _source, manifest, runtime = sessions[session]
        try:
            image, python, config, mounts = prepare_runtime(runtime, args.fixtures, images)
            services = prepare_services(runtime, args.fixtures, images)
        except EXIT_ERRORS as exc:
            raise ValueError(f"{session}: {exc}") from exc
        if not config.get("adapter") and manifest["workload"] != "mini-swe-agent":
            raise ValueError(f"{session}: {manifest['workload']} requires a stateful tool adapter")
        descriptor = {key: manifest[key] for key in ("session", "workload", "trace_id")}
        descriptor.update(runtime=config, runtime_image_id=image)
        pending.append(Session(f"{network}-{index}", descriptor, args.output / f"session-{index:04d}",
                               image, python, mounts, rng.getrandbits(63),
                               rng.uniform(args.launch_gap_min, args.launch_gap_max), services=services))

    args.output.mkdir(parents=True)
    gate = args.output / "start-gate" if args.flood else None
    if gate:
        gate.mkdir()
    report = {"workload": args.workload, "seed": args.seed, "selected_sessions": order,
              "sessions_by_workload": dict(Counter(sessions[key][1]["workload"] for key in order)),
              "storage_driver": storage, "sample_interval_seconds": args.sample_seconds,
              "user_wait": args.user_wait, "inference": "external" if args.inference_endpoint else "local",
              "sessions": {}, "simultaneous_peaks": {}, "peak_observed_containers": 0, "flood": args.flood,
              "full_cohort": {"complete_memory_samples": 0, "complete_page_samples": 0}}
    if page_sampler:
        report.update(page_size_bytes=PAGE_SIZE, physical_page_peaks={},
                      page_sharing_interval_seconds=args.page_sharing_seconds, peak_page_sample_containers=0,
                      page_attribution=args.page_attribution)
    active = []
    report_path = args.output / "summary.json"
    with (args.output / "memory.jsonl").open("w", buffering=1) as stream, ExitStack() as stack:
        try:
            docker("network", "create", "--driver", "bridge",
                   *([] if args.inference_endpoint else ["--internal"]), network)
            stack.callback(remove_network, network)
            grouped = [session for session in pending if session.services]
            if grouped:
                for session, subnet in zip(grouped, service_subnets(len(grouped))):
                    session.service_subnet = str(subnet)
            endpoint = inference_endpoint(stack, network, [sessions[key][0] for key in order],
                                          args.inference_endpoint)
            began = next_launch = next_sample = next_page_sample = time.monotonic()
            limit = args.concurrency or len(order)
            while pending or active:
                now = time.monotonic()
                if pending and len(active) < limit and now >= next_launch:
                    session = pending.popleft()
                    stack.callback(remove_container, session)
                    try:
                        session.launch(network, endpoint, args.user_wait, gate)
                    except EXIT_ERRORS as exc:
                        try:
                            report["sessions"][session.manifest["session"]] = session.collect(None, str(exc))
                        finally:
                            remove_container(session)
                        if gate:
                            raise RuntimeError(f"full cohort could not start: {session.manifest['session']}") from exc
                    else:
                        active.append(session)
                        next_sample = min(next_sample, time.monotonic())
                    next_launch = time.monotonic() + (0 if gate else session.launch_gap)
                    if gate:
                        if pending:
                            continue
                        began = next_sample = next_page_sample = time.monotonic()
                        for member in active:
                            member.started = began
                        (gate / "release").touch()
                now = time.monotonic()
                if active and now >= next_sample:
                    ids = [container_id for session in active
                           for container_id in (session.container_id, *session.service_ids)]
                    inspected = json.loads(docker("inspect", *ids))
                    states = {row["Id"]: row["State"] for row in inspected}
                    scan = page_sampler if page_sampler and now >= next_page_sample else None
                    if scan and args.freeze_page_samples:
                        states = sample_frozen(active, ids, stream, now - began, report, scan)
                    else:
                        sample_batch(active, states, stream, now - began, report, scan)
                    if scan:
                        next_page_sample = time.monotonic() + args.page_sharing_seconds
                    for session in active[:]:
                        state = states[session.container_id]
                        timed_out = (state["Running"] and args.timeout is not None
                                     and now - session.started >= args.timeout)
                        failed_service = any(not states[service]["Running"] for service in session.service_ids)
                        if state["Running"] and (timed_out or failed_service):
                            docker("stop", "--time", "2", session.container_id)
                        if timed_out or failed_service or not state["Running"]:
                            reason = ("session timeout" if timed_out else
                                      "service container exited" if failed_service else None)
                            report["sessions"][session.manifest["session"]] = session.collect(
                                None if timed_out else state["ExitCode"], reason)
                            remove_container(session)
                            active.remove(session)
                    next_sample = now + args.sample_seconds
                if pending or active:
                    time.sleep(0.05)
        finally:
            for session in active:
                try:
                    docker("stop", "--time", "2", session.container_id, check=False)
                    report["sessions"][session.manifest["session"]] = session.collect(None, "run interrupted")
                except EXIT_ERRORS as exc:
                    report.setdefault("cleanup_errors", []).append(str(exc))
                finally:
                    try:
                        remove_container(session)
                    except EXIT_ERRORS as exc:
                        report.setdefault("cleanup_errors", []).append(str(exc))
            write_json(report_path, report)
    print(report_path)
    failed = any(row["returncode"] != 0 or row.get("error") for row in report["sessions"].values())
    page_coverage = report.get("peak_page_sample_containers", 0)
    if page_sampler and (page_coverage == 0 or (gate and page_coverage < len(order))):
        print("No complete physical-page sample at the requested cohort size; see memory.jsonl.")
        failed = True
    return int(failed)


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--output", type=Path, required=True, help="fresh output directory")
    parser.add_argument("--fixtures", type=Path, help="session-ID to OCI runtime configuration")
    parser.add_argument("--session", action="append", help="select one exact session ID, repeatable")
    parser.add_argument("--inference-endpoint", default=os.environ.get("RESULTS_INFERENCE_ENDPOINT"),
                        help="external /v1/inference URL; otherwise serve selected traces locally")
    parser.add_argument("--concurrency", type=int, help="maximum live containers (default: all sessions)")
    parser.add_argument("--flood", action="store_true", help="stage the whole workload, then start replay together")
    parser.add_argument("--page-sharing-seconds", type=float,
                        help="sample shared physical frames at this interval (host CAP_SYS_ADMIN and NumPy)")
    parser.add_argument("--page-attribution", action="store_true",
                        help="break down physical page samples by mapping path, mode, and pagemap class")
    parser.add_argument('--freeze-page-samples', action='store_true',
                        help='pause session and sidecar containers during physical-page scans; record pause durations')
    parser.add_argument("--sample-seconds", type=float, default=1)
    parser.add_argument("--timeout", type=float, help="optional per-container timeout in seconds")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--launch-gap-min", type=float, default=4)
    parser.add_argument("--launch-gap-max", type=float, default=6)
    parser.add_argument("--no-user-wait", action="store_false", dest="user_wait",
                        help="skip the existing seeded 3–5 minute follow-up waits")
    parser.add_argument("--dry-run", action="store_true", help="list matches without accessing Docker")
    args = parser.parse_args()
    if args.concurrency is not None and args.concurrency < 1:
        parser.error("--concurrency must be positive")
    if (args.page_sharing_seconds is not None and
            (not math.isfinite(args.page_sharing_seconds) or args.page_sharing_seconds <= 0)):
        parser.error("--page-sharing-seconds must be positive")
    if args.page_attribution and args.page_sharing_seconds is None:
        parser.error("--page-attribution requires --page-sharing-seconds")
    numbers = (args.sample_seconds, args.launch_gap_min, args.launch_gap_max)
    if (not all(map(math.isfinite, numbers)) or args.sample_seconds <= 0 or
            (args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0)) or
            not 0 <= args.launch_gap_min <= args.launch_gap_max):
        parser.error("sample and timeout must be positive; launch gaps must be ascending and nonnegative")
    args.output = args.output.resolve()
    try:
        if args.inference_endpoint:
            parsed = urlsplit(args.inference_endpoint)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path != "/v1/inference":
                raise ValueError("inference endpoint must be an HTTP(S) /v1/inference URL")
        sessions = load_sessions(args)
        if args.flood and args.concurrency is not None and args.concurrency < len(sessions):
            raise ValueError("--flood requires capacity for every selected session")
        missing = [session for session, (_, _, runtime) in sessions.items() if not runtime]
        if args.dry_run:
            print(json.dumps({"workload": args.workload, "sessions": list(sessions),
                              "missing_fixtures": missing}, indent=2))
            return 0
        if missing:
            raise ValueError("missing OCI fixtures for " + ", ".join(missing))
        if args.output.exists():
            raise ValueError("use a fresh output directory")
        signal.signal(signal.SIGTERM, interrupted)
        return run(args, sessions)
    except KeyboardInterrupt:
        return 130
    except EXIT_ERRORS as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
