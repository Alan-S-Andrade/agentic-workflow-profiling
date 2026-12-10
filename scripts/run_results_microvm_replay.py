#!/usr/bin/env python3
"""Boot one results replay disk with the scale client's Cloud Hypervisor."""
import argparse
import fcntl
import ipaddress
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from numa_cpu_frequency_policy import parse_cpu_list
from results_managed_vmm import ManagedVMM

ROOT = Path(__file__).resolve().parent


def open_existing_or_create_lock(path):
    # O_CREAT on another user's existing /tmp file is rejected by Linux's
    # protected_regular policy, even for root. Open existing locks without it.
    try:
        return open(path, "r+")
    except FileNotFoundError:
        try:
            return open(path, "x+")
        except FileExistsError:
            return open(path, "r+")


def replay_assets():
    hypervisor = os.environ.get("CLOUD_HYPERVISOR_BIN", str(ROOT / ".tools/cloud-hypervisor"))
    kernel = Path(os.environ.get("MICROVM_KERNEL", ROOT / "microvm-assets/vmlinuz"))
    initramfs = Path(os.environ.get("MICROVM_INITRAMFS", f"/boot/initrd.img-{os.uname().release}"))
    if not shutil.which(hypervisor):
        raise ValueError(f"Cloud Hypervisor is missing or is not executable: {hypervisor}")
    for path in (kernel, initramfs):
        if not path.is_file():
            raise ValueError(f"required file missing: {path}")
    return hypervisor, kernel, initramfs


class InferenceRelay(BaseHTTPRequestHandler):
    """Forward HTTP from the guest TAP to the distinct inference server."""

    def do_POST(self):
        if self.path not in ("/v1/inference", "/v1/progress", "/v1/pages", "/v1/resident"):
            self.send_error(404)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= (128 * 1024**2 if self.path == '/v1/pages' else 65536):
                raise ValueError
        except (TypeError, ValueError):
            self.send_error(400, "Invalid inference body size")
            return
        body = self.rfile.read(size)
        if self.path in ('/v1/pages', '/v1/resident'):
            if self.server.cohort_output is None:
                self.send_error(404)
                return
            if self.path == '/v1/pages':
                directory = self.server.cohort_output / 'page-snapshots'
                directory.mkdir(exist_ok=True)
                target = directory / f'{time.monotonic_ns()}.json.gz'
                temporary = target.with_suffix('.partial')
                temporary.write_bytes(body)
                temporary.replace(target)
            else:
                marker=json.loads(body)
                marker['monotonic_seconds']=time.monotonic()
                (self.server.cohort_output / 'resident.json').write_text(json.dumps(marker))
                while self.server.retain_until and not self.server.retain_until.exists():
                    time.sleep(.1)
            self.send_response(204)
            self.end_headers()
            return
        if self.path == "/v1/progress":
            if self.server.progress_log is None:
                self.send_error(404)
                return
            try:
                entry = json.loads(body)
                if (entry["event"] not in ("start", "finish")
                        or entry["phase"] not in ("inference", "tool", "user_wait")
                        or type(entry["index"]) is not int or entry["index"] < 0):
                    raise ValueError
            except (TypeError, ValueError, KeyError):
                self.send_error(400, "Invalid live progress event")
                return
            entry["monotonic_seconds"] = time.monotonic()
            with self.server.progress_log.open("a") as log:
                log.write(json.dumps(entry) + "\n")
            self.send_response(204)
            self.end_headers()
            return
        if self.server.turn_log is not None:
            try:
                turn = json.loads(body).get("turn")
            except (ValueError, AttributeError):
                turn = None
            if type(turn) is int:
                entry = {"turn": turn, "monotonic_seconds": time.monotonic()}
                with self.server.turn_log.open("a") as log:
                    log.write(json.dumps(entry) + "\n")
        if self.server.cohort_release:
            turn = json.loads(body).get('turn')
            if turn == 1:
                (self.server.cohort_output / 'ready.json').write_text(json.dumps({'monotonic_seconds': time.monotonic()}))
                while not self.server.cohort_release.exists():
                    time.sleep(.1)
        request = Request(self.server.endpoint, body, {"Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=900) as response:
                status, payload = response.status, response.read()
        except HTTPError as exc:
            with exc:
                status, payload = exc.code, exc.read()
        except (OSError, ValueError):
            self.send_error(502, "Inference server unavailable")
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


def sudo(*args, **kwargs):
    return subprocess.run(["sudo", "-n", *args], check=True, text=True, **kwargs)


def read_disk(disk, name):
    return subprocess.check_output(
        ["debugfs", "-R", f"cat /results-replay/{name}", str(disk)],
        stderr=subprocess.DEVNULL, text=True,
    )


def guest_memory_options(memory_mib, prefault=False, policy="default"):
    memory = f"size={memory_mib}M"
    if policy != "default":
        # Keep allocation, page size, and backing identical between paired runs.
        memory += (f",mergeable={'on' if policy == 'ksm' else 'off'}"
                   ",shared=off,prefault=on,hugepages=off,thp=off")
    elif prefault:
        memory += ",prefault=on"
    return memory


def materialize_disk(source, target):
    """Create a private writable raw disk from a raw or zstd-packed catalog disk."""
    if source.name.endswith(".ext4.zst"):
        subprocess.run(["zstd", "-q", "-d", "--sparse", str(source), "-o", str(target)], check=True)
    else:
        subprocess.run(["cp", "--reflink=never", "--sparse=always", "--", str(source), str(target)],
                       check=True)


def stop_guest(_signum, _frame):
    raise InterruptedError("experiment stopped the guest")


def run_vmm(command, log, output, timeout):
    """Measure resident VMM memory, including guest RAM and device overhead."""
    started = time.monotonic()
    peak = 0
    with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as proc:
        (output / 'vmm-pid').write_text(str(proc.pid))
        try:
            while proc.poll() is None:
                try:
                    with Path(f"/proc/{proc.pid}/smaps_rollup").open() as stream:
                        resident = next(int(line.split()[1]) * 1024 for line in stream
                                        if line.startswith("Pss:"))
                    peak = max(peak, resident)
                    temporary = output / ".memory.json"
                    temporary.write_text(json.dumps({"resident_bytes": resident, "peak_bytes": peak}))
                    temporary.replace(output / "memory.json")
                except (ProcessLookupError, FileNotFoundError, StopIteration):
                    pass
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    proc.wait(timeout=min(0.5, remaining))
                except subprocess.TimeoutExpired:
                    pass
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, command)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def unused_subnet():
    routes = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "show", "table", "all"]))
    occupied = [ipaddress.IPv4Network(row["dst"], strict=False) for row in routes
                if row.get("dst") not in (None, "default")]
    for subnet in ipaddress.IPv4Network("10.250.0.0/16").subnets(new_prefix=30):
        if not any(subnet.overlaps(route) for route in occupied):
            return subnet
    raise RuntimeError("no free inference guest subnet in 10.250.0.0/16")


@contextmanager
def inference_network(remote, outbound=False, turn_log=None, progress_log=None,
                      cohort_output=None, cohort_release=None, retain_until=None):
    tap = f"rvmt{os.getpid()}"[:15]
    server = server_thread = firewall_rule = None
    tap_created = False
    nat_rules = []
    forwarding_active = False
    try:
        with open_existing_or_create_lock("/tmp/results-microvm-network.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subnet = unused_subnet()
            gateway, guest = map(str, subnet.hosts())
            sudo("ip", "tuntap", "add", "dev", tap, "mode", "tap", "user", str(os.getuid()))
            tap_created = True
            sudo("ip", "addr", "add", f"{gateway}/{subnet.prefixlen}", "dev", tap)
            sudo("ip", "link", "set", tap, "up")
        server = ThreadingHTTPServer((gateway, 0), InferenceRelay)
        server.endpoint = remote
        server.turn_log = turn_log
        server.progress_log = progress_log
        server.cohort_output = cohort_output
        server.cohort_release = cohort_release
        server.retain_until = retain_until
        if outbound:
            with open_existing_or_create_lock("/tmp/results-microvm-forwarding.lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                state_file = Path("/tmp/results-microvm-forwarding.json")
                state = json.loads(state_file.read_text()) if state_file.exists() else {
                    "count": 0, "original": Path("/proc/sys/net/ipv4/ip_forward").read_text().strip()}
                if state["count"] == 0:
                    sudo("sysctl", "-w", "net.ipv4.ip_forward=1", capture_output=True)
                state["count"] += 1
                state_file.write_text(json.dumps(state))
                forwarding_active = True
            route = json.loads(subprocess.check_output(["ip", "-j", "route", "get", "1.1.1.1"]))[0]
            uplink = route["dev"]
            nat_rules = [
                ("filter", ["FORWARD", "-i", tap, "-o", uplink, "-j", "ACCEPT"]),
                ("filter", ["FORWARD", "-i", uplink, "-o", tap, "-m", "conntrack",
                            "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"]),
                ("nat", ["POSTROUTING", "-s", f"{guest}/32", "-o", uplink, "-j", "MASQUERADE"]),
            ]
            for table, rule_args in nat_rules:
                sudo("iptables", "-t", table, "-I", *rule_args)
        if shutil.which("firewall-cmd") and subprocess.run(
            ["sudo", "-n", "firewall-cmd", "--state"], capture_output=True
        ).returncode == 0:
            rule = (f'rule family="ipv4" source address="{guest}" destination address="{gateway}" '
                    f'port port="{server.server_port}" protocol="tcp" accept')
            zone = sudo("firewall-cmd", "--get-default-zone", capture_output=True).stdout.strip()
            sudo("firewall-cmd", f"--zone={zone}", "--add-rich-rule", rule, capture_output=True)
            firewall_rule = zone, rule
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        endpoint = f"http://{gateway}:{server.server_port}/v1/inference"
        yield tap, (f"results_replay_ip={guest}/{subnet.prefixlen} "
                    f"results_replay_gateway={gateway} results_replay_endpoint={endpoint}")
    finally:
        for table, rule_args in reversed(nat_rules):
            subprocess.run(["sudo", "-n", "iptables", "-t", table, "-D", *rule_args],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if forwarding_active:
            with open_existing_or_create_lock("/tmp/results-microvm-forwarding.lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                state_file = Path("/tmp/results-microvm-forwarding.json")
                state = json.loads(state_file.read_text())
                state["count"] -= 1
                if state["count"] == 0:
                    subprocess.run(["sudo", "-n", "sysctl", "-w",
                                    f"net.ipv4.ip_forward={state['original']}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    state_file.unlink()
                else:
                    state_file.write_text(json.dumps(state))
        if server_thread:
            server.shutdown()
            server_thread.join()
        if server:
            server.server_close()
        try:
            if firewall_rule:
                zone, rule = firewall_rule
                sudo("firewall-cmd", f"--zone={zone}", "--remove-rich-rule", rule, capture_output=True)
        finally:
            if tap_created:
                sudo("ip", "link", "delete", tap)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("disk", type=Path, help="prepared disk.ext4 or disk.ext4.zst")
    parser.add_argument("--session-manifest", type=Path,
                        help="catalog replay manifest to inject into a shared boot image")
    parser.add_argument("--setup-script", type=Path,
                        help="session setup script to run inside the guest before replay")
    parser.add_argument("--fetch-manifest", type=Path,
                        help="session fetch descriptor to copy into the guest")
    parser.add_argument("--writable-mib", type=int, default=16384,
                        help="sparse private guest capacity for runtime fetching")
    parser.add_argument("--process-profile", action="store_true",
                        help="trace guest process launches and per-process CPU during tool calls")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cpus", type=int, default=2, help="guest vCPU count")
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--cpu-node", type=int, help="run VMM threads on this host NUMA node's allowed CPUs")
    parser.add_argument("--memory-node", type=int, help="bind VMM allocations to this host NUMA node")
    parser.add_argument("--prefault", action="store_true", help="populate guest RAM at VM startup")
    parser.add_argument("--guest-memory-policy", choices=("default", "private", "ksm"), default="default",
                        help="paired-study guest RAM: private baseline or KSM-eligible; both prefault 4 KiB pages")
    parser.add_argument("--ram-only", action="store_true",
                        help="require the writable VM output/disk on tmpfs and host swap disabled")
    parser.add_argument('--cohort-release', type=Path, help='wait before first inference until this host file exists')
    parser.add_argument('--retain-until', type=Path, help='retain completed guest/tool contexts until this host file exists')
    parser.add_argument('--page-snapshots', action='store_true', help='hash resident guest pages and attribute file origins at fixed turn checkpoints')
    parser.add_argument('--tool-observation',action='store_true',help='record guest exec events, live mappings and dispatch bindings during tools')
    parser.add_argument('--freeze-root-for-attribution',action='store_true',help='FIFREEZE guest root while waiting at the resident gate')
    parser.add_argument("--log-turn-arrivals", action="store_true", help="record host timestamps for inference requests")
    parser.add_argument("--managed-placement", action="store_true", help="enable phase telemetry and placement control")
    parser.add_argument("--timeout", type=float, default=3600, help="whole VM timeout in seconds")
    parser.add_argument("--inference-endpoint", default=os.environ.get("RESULTS_INFERENCE_ENDPOINT"),
                        help="server's /v1/inference URL (or RESULTS_INFERENCE_ENDPOINT)")
    pacing = parser.add_mutually_exclusive_group()
    pacing.add_argument("--profile-first-turn", action="store_true")
    pacing.add_argument("--user-wait", action="store_true", help="sample 3–5 minute gaps before follow-up turns")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if not args.inference_endpoint:
        parser.error("set --inference-endpoint or RESULTS_INFERENCE_ENDPOINT to the results server")
    if min(args.cpus, args.memory_mib, args.timeout) <= 0:
        parser.error("CPU count, memory, and timeout must be positive")
    if args.process_profile and not args.session_manifest:
        parser.error("--process-profile requires a shared-boot session manifest")
    if args.freeze_root_for_attribution and not args.retain_until:
        parser.error('--freeze-root-for-attribution requires --retain-until')
    if args.tool_observation:args.page_snapshots=True
    if args.guest_memory_policy != "default" and args.managed_placement:
        parser.error("explicit guest memory policies require unmanaged placement")
    if args.managed_placement and (args.cpu_node not in (0, 1) or args.memory_node not in (0, 1) or not args.user_wait):
        parser.error("managed placement requires --cpu-node and --memory-node on nodes 0/1 and --user-wait")
    try:
        hypervisor, kernel, initramfs = replay_assets()
    except ValueError as exc:
        parser.error(str(exc))
    if not args.disk.is_file():
        parser.error(f"required file missing: {args.disk}")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("/dev/kvm must be readable and writable")
    prefix = []
    nodes = Path("/sys/devices/system/node")
    if not args.managed_placement and args.cpu_node is not None:
        try:
            cpus = parse_cpu_list((nodes / f"node{args.cpu_node}/cpulist").read_text())
        except OSError as exc:
            parser.error(str(exc))
        allowed = sorted(cpus & os.sched_getaffinity(0))
        if not allowed:
            parser.error(f"no allowed CPUs on NUMA node {args.cpu_node}")
        prefix += ["taskset", "--cpu-list", ",".join(map(str, allowed))]
    if not args.managed_placement and args.memory_node is not None:
        if args.memory_node not in parse_cpu_list((nodes / "online").read_text()):
            parser.error(f"memory node {args.memory_node} is offline")
        prefix += ["numactl", f"--membind={args.memory_node}"]
    signal.signal(signal.SIGTERM, stop_guest)
    try:
        url = urlsplit(args.inference_endpoint)
        if (url.scheme not in ("http", "https") or not url.hostname or url.path != "/v1/inference"
                or any(char.isspace() for char in args.inference_endpoint)):
            parser.error("inference endpoint must be an HTTP(S) URL ending in /v1/inference")
        output = args.output.resolve()
        output.mkdir(parents=True)
        if args.ram_only:
            from results_container_storage import require_tmpfs
            require_tmpfs(output)
            swap = next(line for line in Path('/proc/meminfo').read_text().splitlines()
                        if line.startswith('SwapTotal:'))
            if int(swap.split()[1]):
                raise ValueError("--ram-only requires host swap disabled")
        disk = output / "disk.ext4"
        materialize_disk(args.disk, disk)
        if args.session_manifest:
            checked = subprocess.run(["e2fsck", "-p", str(disk)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if checked.returncode not in (0, 1):
                raise RuntimeError(f"shared source filesystem check failed: {checked.stderr.decode(errors='replace')}")
            if args.writable_mib < 1024:
                parser.error("--writable-mib must be at least 1024 for shared boot")
            if disk.stat().st_size < args.writable_mib * 1024 * 1024:
                with disk.open("r+b") as stream:
                    stream.truncate(args.writable_mib * 1024 * 1024)
                subprocess.run(["resize2fs", str(disk)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if not args.setup_script or not args.fetch_manifest:
                parser.error("shared boot requires --setup-script and --fetch-manifest")
            source = json.loads(args.session_manifest.read_text())
            fetch = json.loads(args.fetch_manifest.read_text())
            if (source.get("session"), source.get("trace_id")) != (
                    fetch.get("session"), fetch.get("trace_id")):
                parser.error("session and fetch manifests identify different traces")
            source.pop("events", None)
            source["runtime"] = {"workdir": "/work/source", "env": {}}
            if source["workload"] == "mini-swe-agent":
                source["runtime"]["adapter"] = [
                    "/usr/bin/env", "python3", "/results-replay/docker-bash-adapter.py"]
            elif source["workload"] in ("DABstep", "tau2-bench"):
                source["runtime"]["adapter"] = [
                    "/usr/bin/env", "python3", "/results-replay/container-stream-adapter.py"]
            elif source["workload"] == "harvey-labs":
                source["runtime"]["adapter"] = [
                    "/work/harvey-venv/bin/python", "/results-replay/harvey-adapter.py"]
            elif source["workload"] == "terminal-bench":
                source["runtime"]["adapter"] = [
                    "/usr/bin/env", "python3", "/results-replay/terminal-adapter.py"]
            source["runtime_image_id"] = json.loads(read_disk(disk, "manifest.json"))["runtime_image_id"]
            embedded = output / "shared-manifest.json"
            embedded.write_text(json.dumps(source))
            init = output / "shared-init"
            init.write_text(
                "#!/bin/sh\n"
                "mount -t proc proc /proc\nmount -t sysfs sysfs /sys\n"
                "mount -t devtmpfs devtmpfs /dev\nmkdir -p /dev/pts /dev/shm /run\n"
                "mount -t devpts devpts /dev/pts\n"
                "mount -t tmpfs -o mode=1777,size=64m tmpfs /dev/shm\n"
                "mkdir -p /sys/fs/cgroup\n"
                "mount -t cgroup2 none /sys/fs/cgroup 2>/dev/null || true\n"
                "if [ -f /results-replay/overlay.ko ]; then "
                "/results-replay/busybox insmod /results-replay/overlay.ko 2>/dev/null || true; fi\n"
                "/results-replay/busybox ip link set lo up\n"
                "/usr/bin/env python3 /results-replay/shared-guest.py\n"
                "sync\necho 1 > /proc/sys/kernel/sysrq\n"
                "echo o > /proc/sysrq-trigger\nwhile :; do sleep 60; done\n")
            helper = ROOT / "results_microvm_shared_guest.py"
            overlay = Path(f"/lib/modules/{os.uname().release}/kernel/fs/overlayfs/overlay.ko")
            commands = output / "debugfs.commands"
            commands.write_text(
                "rm /results-replay/manifest.json\n"
                "rm /results-replay/setup.sh\n"
                "rm /results-replay/fetch-manifest.json\n"
                "rm /results-replay/guest.py\n"
                "rm /results-replay/shared-guest.py\n"
                "rm /results-replay/docker-bash-adapter.py\n"
                "rm /results-replay/container-stream-adapter.py\n"
                "rm /results-replay/harvey-adapter.py\n"
                "rm /results-replay/terminal-adapter.py\n"
                f"write {embedded} /results-replay/manifest.json\n"
                f"write {args.setup_script.resolve()} /results-replay/setup.sh\n"
                f"write {args.fetch_manifest.resolve()} /results-replay/fetch-manifest.json\n"
                f"write {ROOT / 'results_microvm_guest.py'} /results-replay/guest.py\n"
                f"write {helper} /results-replay/shared-guest.py\n"
                f"write {ROOT / 'results_microvm_docker_bash_adapter.py'} /results-replay/docker-bash-adapter.py\n"
                f"write {ROOT / 'results_microvm_container_stream_adapter.py'} /results-replay/container-stream-adapter.py\n"
                f"write {ROOT / 'results_harvey_guest_adapter.py'} /results-replay/harvey-adapter.py\n"
                f"write {ROOT / 'results_terminal_guest_adapter.py'} /results-replay/terminal-adapter.py\n"
                "rm /results-replay/init\n"
                f"write {init} /results-replay/init\n"
                "set_inode_field /results-replay/init mode 0100755\n"
                "set_inode_field /results-replay/setup.sh mode 0100755\n")
            if args.process_profile:
                commands.write_text(commands.read_text() +
                    "rm /results-replay/process-trace.py\n" +
                    f"write {ROOT / 'results_microvm_process_trace.py'} /results-replay/process-trace.py\n")
            if overlay.is_file():
                commands.write_text(commands.read_text() +
                                    "rm /results-replay/overlay.ko\n" +
                                    f"write {overlay} /results-replay/overlay.ko\n")
            if source["workload"] == "DABstep":
                inputs = fetch["inputs"]
                commands.write_text(commands.read_text() +
                    "rm /results-replay/dabstep-adapter.py\n" +
                    f"write {ROOT / 'results_dabstep_guest_adapter.py'} /results-replay/dabstep-adapter.py\n" +
                    "".join(f"rm /results-replay/{name}\n"
                            f"write {inputs[name]['path']} /results-replay/{name}\n"
                            for name in ("fixed_interpreter.py", "smolagents_v1_26_0_executor.py")))
            if source["workload"] == "tau2-bench":
                commands.write_text(commands.read_text() +
                    "rm /results-replay/tau2-adapter.py\n"
                    "rm /results-replay/Dockerfile.tau2-replay\n" +
                    f"write {ROOT / 'results_tau2_replay_adapter.py'} /results-replay/tau2-adapter.py\n" +
                    f"write {ROOT.parent / 'traces/Dockerfile.tau2-replay'} /results-replay/Dockerfile.tau2-replay\n")
            if source["workload"] == "terminal-bench" and fetch["inputs"].get("task_differences"):
                recorded = Path(fetch["inputs"]["recorded_task_path"])
                archive = output / "recorded-task.tar"
                subprocess.run(["tar", "-cf", str(archive), "-C", str(recorded), "."], check=True)
                commands.write_text(commands.read_text() +
                    "rm /results-replay/recorded-task.tar\n" +
                    f"write {archive} /results-replay/recorded-task.tar\n")
            subprocess.run(["debugfs", "-w", "-f", str(commands), str(disk)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        descriptor = json.loads(read_disk(disk, "manifest.json"))
        if "trace_id" not in descriptor or "events" in descriptor:
            parser.error("rebuild this disk with the network inference builder")
        if args.cohort_release or args.retain_until or args.page_snapshots or args.tool_observation:
            sources = {'guest.py': ROOT / 'results_microvm_guest.py'}
            if args.page_snapshots:
                sources['page-snapshot.py'] = ROOT / 'results_microvm_page_snapshot.py'
            if args.tool_observation:
                sources.update({'runtime-observer.py':ROOT/'results_microvm_runtime_observer.py',
                                'elf_attribution.py':ROOT/'results_elf_attribution.py',
                                'process-trace.py':ROOT/'results_microvm_process_trace.py'})
            for target, source in sources.items():
                commands = output / f'install-{target}.debugfs'
                commands.write_text(f'rm /results-replay/{target}\nwrite {source} /results-replay/{target}\n')
                subprocess.run(['debugfs', '-w', '-f', str(commands), str(disk)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                if read_disk(disk, target) != source.read_text():
                    raise RuntimeError(f'could not install cohort driver: {target}')
            if args.tool_observation:
                vendor=Path(os.environ.get('RESULTS_ELF_VENDOR',ROOT/'.tools/elf-analysis/vendor'))
                if not (vendor/'elftools/__init__.py').is_file():raise ValueError('verified ELF vendor package is missing')
                commands=output/'install-elf-vendor.debugfs'
                lines=['mkdir /results-replay/vendor']
                for path in sorted(vendor.rglob('*')):
                    target='/results-replay/vendor/'+str(path.relative_to(vendor))
                    if path.is_dir():lines.append('mkdir '+target)
                    elif path.suffix=='.py':lines.append(f'write {path} {target}')
                commands.write_text('\n'.join(lines)+'\n')
                subprocess.run(['debugfs','-w','-f',str(commands),str(disk)],check=True,
                               stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        if args.managed_placement and not args.session_manifest:
            source = ROOT / "results_microvm_guest.py"
            for operation in ("rm /results-replay/guest.py", f'write "{source}" /results-replay/guest.py'):
                subprocess.run(["debugfs", "-w", "-R", operation, str(disk)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if read_disk(disk, "guest.py") != source.read_text():
                raise RuntimeError("could not install live progress driver on the private replay disk")
        if (args.profile_first_turn or args.user_wait) and (
            "results_replay_profile" not in read_disk(disk, "guest.py")
        ):
            parser.error("rebuild this disk to enable profiling and user pacing")
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    memory = guest_memory_options(args.memory_mib, args.prefault, args.guest_memory_policy)
    (output / "memory-policy.json").write_text(json.dumps({
        "policy": args.guest_memory_policy, "hypervisor_memory": memory,
        "ram_only": args.ram_only, "cpus": args.cpus, "seed": args.seed,
        "requires_runtime_verification": args.guest_memory_policy != "default",
    }, indent=2) + "\n")
    command = [
        *prefix, hypervisor, "--kernel", str(kernel), "--initramfs", str(initramfs),
        "--disk", f"path={disk},image_type=raw",
        "--cpus", f"boot={args.cpus},max={args.cpus}",
        "--memory", memory,
        "--console", "off", "--serial", f"file={output / 'serial.log'}",
    ]
    failure = None
    with (output / "vmm.log").open("w") as log:
        try:
            turn_log = output / "turn-arrivals.jsonl" if args.log_turn_arrivals else None
            with inference_network(args.inference_endpoint, outbound=bool(args.session_manifest),
                                   turn_log=turn_log,
                                   progress_log=output / "progress.jsonl" if args.managed_placement else None,
                                   cohort_output=output, cohort_release=args.cohort_release,
                                   retain_until=args.retain_until) as (tap, params):
                cmdline = f"root=/dev/vda rootfstype=ext4 rw init=/results-replay/init console=ttyS0 panic=1 {params}"
                cmdline += (f" results_replay_profile={int(args.profile_first_turn)}"
                            f" results_replay_user_wait={int(args.user_wait)} results_replay_seed={args.seed}"
                            f" results_replay_process_profile={int(args.process_profile or args.tool_observation)}"
                            f" results_replay_live_progress={int(args.managed_placement)}")
                cmdline += (f' results_replay_retain={int(args.retain_until is not None)}'
                            f' results_replay_page_snapshots={int(args.page_snapshots)}'
                            f' results_replay_tool_observation={int(args.tool_observation)}'
                            f' results_replay_freeze_root={int(args.freeze_root_for_attribution)}')
                command += ["--net", f"tap={tap}", "--cmdline", cmdline]
                if args.managed_placement:
                    vm = ManagedVMM(output, hypervisor, args.memory_mib, args.cpu_node, args.memory_node, log)
                    vm.run(command, args.timeout)
                else:
                    run_vmm(command, log, output, args.timeout)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            failure = str(exc)
    try:
        names = ["summary.json", "timings.jsonl", "setup.log"]
        if args.process_profile:
            names += ["process-profile.json", "process-events.jsonl", "process-trace-stderr.log"]
        if args.tool_observation:
            names += ['process-profile.json','process-events.jsonl','tool-boundaries.csv',
                      'runtime-observations.jsonl','runtime-observer-summary.json','observation-stderr.log']
        for name in names:
            try:
                content = read_disk(disk, name)
            except subprocess.CalledProcessError:
                if name.startswith("process-"):
                    continue
                raise
            if content:
                (output / name).write_text(content)
        if failure and not (output / "summary.json").exists():
            (output / "summary.json").write_text(json.dumps({
                "status": "partial", "session": descriptor["session"], "error": failure,
            }) + "\n")
        summary = json.loads((output / "summary.json").read_text())
        if args.process_profile and (output / "process-profile.json").is_file():
            process_profile = json.loads((output / "process-profile.json").read_text())
            tool_count = sum(json.loads(line).get("kind") == "tool" for line in
                             (output / "timings.jsonl").read_text().splitlines())
            if process_profile.get("marker_events") != 2 * tool_count:
                failure = (failure or "process trace lacks tool boundary markers: "
                           f"{process_profile.get('marker_events')} for {tool_count} tools")
            elif tool_count and not process_profile.get("cpu_by_action"):
                failure = failure or "process trace has no CPU attributed to tool actions"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Missing or invalid guest summary: {exc}\nSee {output / 'serial.log'}\n")
    print(json.dumps(summary))
    if (failure or summary.get("status") != "completed" or not (output / "timings.jsonl").is_file()
            or (args.process_profile and summary.get("process_profile_status") != "completed")):
        parser.exit(1, f"Replay did not complete with timings. See {output}\n")


if __name__ == "__main__":
    main()
