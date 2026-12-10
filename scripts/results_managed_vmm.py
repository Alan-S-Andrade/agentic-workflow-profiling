"""NUMA placement and checkpoint operations for a running Results replay VM."""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from microvm_disk_tier import api, normalize_kvm_clock, spill_to_disk
from microvm_lru_tiering import residency
from numa_cpu_frequency_policy import parse_cpu_list


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(path)


class ManagedVMM:
    def __init__(self, output, hypervisor, memory_mib, cpu_node, memory_node, log):
        self.output = output
        self.hypervisor = hypervisor
        self.memory_ceiling_mib = memory_mib
        self.cpu_node, self.memory_node = cpu_node, memory_node
        self.log = log
        self.cgroup = Path(f"/sys/fs/cgroup/results-replay-vm-{os.getpid()}")
        self.runtime_dir = None
        self.proc = None
        self.checkpoint = output / "checkpoint"
        self.last_request = None
        self.peak_resident = 0
        allowed = os.sched_getaffinity(0)
        self.cpus = {node: allowed & parse_cpu_list(
            Path(f"/sys/devices/system/node/node{node}/cpulist").read_text()) for node in (0, 1)}
        if not all(self.cpus.values()):
            raise ValueError("dynamic placement needs allowed CPUs on both NUMA nodes")

    def set_cgroup(self, name, value):
        subprocess.run(["sudo", "-n", "tee", str(self.cgroup / name)], input=str(value) + "\n",
                       text=True, stdout=subprocess.DEVNULL, check=True)

    def bind(self, cpu_node, memory_node):
        self.set_cgroup("cpuset.cpus", ",".join(map(str, sorted(self.cpus[cpu_node]))))
        self.set_cgroup("cpuset.mems", memory_node)
        allowed = parse_cpu_list((self.cgroup / "cpuset.cpus.effective").read_text())
        if allowed != self.cpus[cpu_node] or (self.cgroup / "cpuset.mems.effective").read_text().strip() != str(memory_node):
            raise RuntimeError("VMM's effective CPU or memory binding does not match its placement")

    def start(self, command):
        (self.runtime_dir / "api.sock").unlink(missing_ok=True)
        self.proc = subprocess.Popen(
            ["setpriv", "--pdeathsig", "SIGKILL", "sh", "-c", 'kill -STOP "$$"; exec "$@"', "results-vmm",
             *command, "--api-socket", f"path={self.runtime_dir / 'api.sock'}"],
            stdout=self.log, stderr=subprocess.STDOUT,
        )
        pid = self.proc.pid
        status = Path(f"/proc/{pid}/status")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.proc.poll() is None:
            if any(line.startswith("State:\tT") for line in status.read_text().splitlines()):
                self.set_cgroup("cgroup.procs", pid)
                os.kill(pid, signal.SIGCONT)
                return
            time.sleep(0.01)
        raise RuntimeError("VMM did not stop for initial cgroup placement")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def verify_memory(self, node):
        before = residency(self.proc.pid)
        if sum(before.values()) and before.get(node, 0) >= 0.95 * sum(before.values()):
            return
        subprocess.run(["sudo", "-n", "migratepages", str(self.proc.pid), str(1 - node), str(node)],
                       check=True, timeout=30)
        after = residency(self.proc.pid)
        if not after or after.get(node, 0) < 0.95 * sum(after.values()):
            raise RuntimeError(f"could not verify VMM memory on node {node}: {after}")

    def move(self, cpu_node, memory_node):
        # Pause the VMM process, preserving KVM's live clock state. Cloud
        # Hypervisor's pause/resume restores the KVM clock and fails on hosts
        # that reject its realtime clock flags.
        pid = self.proc.pid
        os.kill(pid, signal.SIGSTOP)
        try:
            _, status = os.waitpid(pid, os.WUNTRACED)
            if not os.WIFSTOPPED(status):
                self.proc.returncode = os.waitstatus_to_exitcode(status)
                raise RuntimeError(f"VMM exited before placement change (status {self.proc.returncode})")
            try:
                self.bind(cpu_node, memory_node)
                if memory_node != self.memory_node:
                    self.verify_memory(memory_node)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                self.bind(self.cpu_node, self.memory_node)
                if memory_node != self.memory_node:
                    self.verify_memory(self.memory_node)
                raise
            self.cpu_node, self.memory_node = cpu_node, memory_node
        finally:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass

    def restore(self, cpu_node, memory_node):
        normalize_kvm_clock(self.checkpoint)
        self.bind(cpu_node, memory_node)
        self.start([self.hypervisor, "--restore", f"source_url={self.checkpoint.as_uri()},memory_restore_mode=copy"])
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                info = json.loads(api(self, "info", timeout=1))
            except (OSError, subprocess.SubprocessError):
                time.sleep(0.1)
                continue
            if info["state"].lower() == "paused":
                self.verify_memory(memory_node)
                api(self, "resume")
                self.cpu_node, self.memory_node = cpu_node, memory_node
                shutil.rmtree(self.checkpoint)
                return
            time.sleep(0.1)
        raise RuntimeError("checkpoint did not restore to a paused VM")

    def dispatch(self, request):
        action = request["action"]
        if action == "move" and self.proc:
            self.move(request["cpu_node"], request["memory_node"])
        elif action == "spill" and self.proc:
            try:
                spill_to_disk(self, self.checkpoint, timeout=45)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                # The shared checkpoint helper pauses before it writes the snapshot.
                if json.loads(api(self, "info"))["state"].lower() == "paused":
                    api(self, "resume")
                if self.checkpoint.exists():
                    shutil.rmtree(self.checkpoint)
                raise
            self.proc = None
        elif action == "restore" and self.proc is None:
            try:
                self.restore(request["cpu_node"], request["memory_node"])
            except (OSError, RuntimeError, subprocess.SubprocessError):
                self.stop()
                self.proc = None
                raise
        else:
            raise ValueError(f"invalid action {action} for current VMM state")

    def publish(self, error=None):
        resident = sum(residency(self.proc.pid).values()) if self.proc and self.proc.poll() is None else 0
        self.peak_resident = max(self.peak_resident, resident)
        write_json(self.output / "memory.json", {"resident_bytes": resident, "peak_bytes": self.peak_resident})
        write_json(self.output / "placement-state.json", {
            "pid": self.proc.pid if self.proc else None, "spilled": self.proc is None,
            "cpu_node": self.cpu_node, "memory_node": self.memory_node, "resident_bytes": resident,
            "ack": self.last_request, "error": error,
        })

    def run(self, command, timeout):
        deadline = time.monotonic() + timeout
        request_path = self.output / "placement-request.json"
        error = None
        subprocess.run(["sudo", "-n", "mkdir", str(self.cgroup)], check=True)
        with tempfile.TemporaryDirectory(prefix="results-vmm-") as socket_dir:
            self.runtime_dir = Path(socket_dir)
            try:
                self.bind(self.cpu_node, self.memory_node)
                self.set_cgroup("memory.swap.max", 0)
                self.start(command)
                while self.proc is None or self.proc.poll() is None:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(command, timeout)
                    if request_path.is_file():
                        request = json.loads(request_path.read_text())
                        request_path.unlink()
                        self.last_request = request["id"]
                        try:
                            self.dispatch(request)
                            error = None
                        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                            error = str(exc)
                    try:
                        self.publish(error)
                    except FileNotFoundError:
                        if not self.proc or self.proc.poll() is None:
                            raise
                    time.sleep(0.25)
                if self.proc.returncode:
                    raise subprocess.CalledProcessError(self.proc.returncode, command)
            finally:
                self.stop()
                subprocess.run(["sudo", "-n", "rmdir", str(self.cgroup)], check=True)
                if self.checkpoint.exists():
                    shutil.rmtree(self.checkpoint)
