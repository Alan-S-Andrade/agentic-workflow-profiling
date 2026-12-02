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

ROOT = Path(__file__).resolve().parent


class InferenceRelay(BaseHTTPRequestHandler):
    """Forward HTTP from the guest TAP to the distinct inference server."""

    def do_POST(self):
        if self.path != "/v1/inference":
            self.send_error(404)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 65536:
                raise ValueError
        except (TypeError, ValueError):
            self.send_error(400, "Invalid inference body size")
            return
        request = Request(self.server.endpoint, self.rfile.read(size),
                          {"Content-Type": "application/json"})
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


def materialize_disk(source, target):
    """Create a private writable raw disk from a raw or zstd-packed catalog disk."""
    if source.name.endswith(".ext4.zst"):
        subprocess.run(["zstd", "-q", "-d", "--sparse", str(source), "-o", str(target)], check=True)
    else:
        subprocess.run(["cp", "--reflink=auto", "--sparse=always", "--", str(source), str(target)],
                       check=True)


def stop_guest(_signum, _frame):
    raise InterruptedError("experiment stopped the guest")


def run_vmm(command, log, output, timeout):
    """Measure resident VMM memory, including guest RAM and device overhead."""
    started = time.monotonic()
    peak = 0
    with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as proc:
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
def inference_network(remote):
    tap = f"rvmt{os.getpid()}"[:15]
    server = server_thread = firewall_rule = None
    tap_created = False
    try:
        with open("/tmp/results-microvm-network.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subnet = unused_subnet()
            gateway, guest = map(str, subnet.hosts())
            sudo("ip", "tuntap", "add", "dev", tap, "mode", "tap", "user", str(os.getuid()))
            tap_created = True
            sudo("ip", "addr", "add", f"{gateway}/{subnet.prefixlen}", "dev", tap)
            sudo("ip", "link", "set", tap, "up")
        server = ThreadingHTTPServer((gateway, 0), InferenceRelay)
        server.endpoint = remote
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
        yield tap, f"results_replay_ip={guest}/{subnet.prefixlen} results_replay_endpoint={endpoint}"
    finally:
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
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cpus", type=int, default=2, help="guest vCPU count")
    parser.add_argument("--memory-mib", type=int, default=2048)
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
    hypervisor = os.environ.get("CLOUD_HYPERVISOR_BIN", str(ROOT / ".tools/cloud-hypervisor"))
    kernel = Path(os.environ.get("MICROVM_KERNEL", ROOT / "microvm-assets/vmlinuz"))
    initramfs = Path(os.environ.get("MICROVM_INITRAMFS", f"/boot/initrd.img-{os.uname().release}"))
    for path in (args.disk, kernel, initramfs):
        if not path.is_file():
            parser.error(f"required file missing: {path}")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("/dev/kvm must be readable and writable")
    try:
        url = urlsplit(args.inference_endpoint)
        if (url.scheme not in ("http", "https") or not url.hostname or url.path != "/v1/inference"
                or any(char.isspace() for char in args.inference_endpoint)):
            parser.error("inference endpoint must be an HTTP(S) URL ending in /v1/inference")
        output = args.output.resolve()
        output.mkdir(parents=True)
        disk = output / "disk.ext4"
        materialize_disk(args.disk, disk)
        descriptor = json.loads(read_disk(disk, "manifest.json"))
        if "trace_id" not in descriptor or "events" in descriptor:
            parser.error("rebuild this disk with the network inference builder")
        if (args.profile_first_turn or args.user_wait) and (
            "results_replay_profile" not in read_disk(disk, "guest.py")
        ):
            parser.error("rebuild this disk to enable profiling and user pacing")
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    command = [
        hypervisor, "--kernel", str(kernel), "--initramfs", str(initramfs),
        "--disk", f"path={disk},image_type=raw",
        "--cpus", f"boot={args.cpus},max={args.cpus}",
        "--memory", f"size={args.memory_mib}M",
        "--console", "off", "--serial", f"file={output / 'serial.log'}",
    ]
    failure = None
    signal.signal(signal.SIGTERM, stop_guest)
    with (output / "vmm.log").open("w") as log:
        try:
            with inference_network(args.inference_endpoint) as (tap, params):
                cmdline = f"root=/dev/vda rootfstype=ext4 rw init=/results-replay/init console=ttyS0 panic=1 {params}"
                cmdline += (f" results_replay_profile={int(args.profile_first_turn)}"
                            f" results_replay_user_wait={int(args.user_wait)} results_replay_seed={args.seed}")
                run_vmm([*command, "--net", f"tap={tap}", "--cmdline", cmdline],
                        log, output, args.timeout)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            failure = str(exc)
    try:
        for name in ("summary.json", "timings.jsonl"):
            content = read_disk(disk, name)
            if content:
                (output / name).write_text(content)
        if failure and not (output / "summary.json").exists():
            (output / "summary.json").write_text(json.dumps({
                "status": "partial", "session": descriptor["session"], "error": failure,
            }) + "\n")
        summary = json.loads((output / "summary.json").read_text())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Missing or invalid guest summary: {exc}\nSee {output / 'serial.log'}\n")
    print(json.dumps(summary))
    if failure or summary.get("status") != "completed" or not (output / "timings.jsonl").is_file():
        parser.exit(1, f"Replay did not complete with timings. See {output}\n")


if __name__ == "__main__":
    main()
