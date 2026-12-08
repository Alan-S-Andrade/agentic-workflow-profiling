"""Measure and optionally migrate pages in Cloud Hypervisor's private guest RAM mappings."""
import ctypes
import ctypes.util
import fcntl
import http.client
import os
import socket
import subprocess
import time
from collections import Counter
from functools import cache
from pathlib import Path

from sdebench_mt.metrics import meminfo

PAGE = os.sysconf("SC_PAGE_SIZE")
MPOL_MF_MOVE = 1 << 1
NODE_MEMINFO = "/sys/devices/system/node/node{}/meminfo"


def guest_residency(pid, ram_path):
    """Bytes by host NUMA node, from the named guest RAM VMAs in numa_maps."""
    resident = Counter()
    found = False
    for line in Path(f"/proc/{pid}/numa_maps").read_text().splitlines():
        fields = line.split()
        if f"file={ram_path}" not in fields:
            continue
        found = True
        stats = dict(field.split("=", 1) for field in fields if "=" in field)
        page_bytes = int(stats.get("kernelpagesize_kB", PAGE // 1024)) * 1024
        for key, count in stats.items():
            if key.startswith("N") and key[1:].isdigit():
                resident[int(key[1:])] += int(count) * page_bytes
    if not found:
        raise RuntimeError(f"Guest RAM mapping not found for PID {pid}: {ram_path}")
    return dict(resident)


def reclaimable_bytes(node):
    stats = meminfo(NODE_MEMINFO.format(node))
    return (stats["MemFree"] + stats.get("Inactive(file)", 0)) << 10


def gpu_memory():
    output = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
         "--format=csv,noheader,nounits"], text=True, timeout=5)
    total, used, free = (int(field) << 20 for field in output.strip().split(","))
    return {"total_bytes": total, "used_bytes": used, "free_bytes": free}


@cache
def move_pages_function():
    lib = ctypes.CDLL(ctypes.util.find_library("numa") or "libnuma.so.1", use_errno=True)
    move = lib.numa_move_pages
    move.argtypes = [
        ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.c_int,
    ]
    move.restype = ctypes.c_long
    return move


def move_guest_pages(pid, ram_path, source, target):
    """Move resident guest pages in bounded batches. Capture per-page kernel errors."""
    move = move_pages_function()

    def call(addresses, target_node=None):
        count = len(addresses)
        pages = (ctypes.c_void_p * count)(*addresses)
        status = (ctypes.c_int * count)(*([-4096] * count))
        nodes = None if target_node is None else (ctypes.c_int * count)(*([target_node] * count))
        rc = move(pid, count, pages, nodes, status, MPOL_MF_MOVE if nodes is not None else 0)
        if rc < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return status

    outcomes = Counter()
    for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or fields[5] != str(ram_path):
            continue
        start, end = (int(bound, 16) for bound in fields[0].split("-"))
        batch_bytes = 4096 * PAGE
        for lo in range(start, end, batch_bytes):
            addresses = range(lo, min(end, lo + batch_bytes), PAGE)
            selected = [addr for addr, node in zip(addresses, call(addresses)) if node == source]
            if selected:
                outcomes.update(call(selected, target))
    return dict(outcomes)


class HypervisorAPI(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def vm_action(vm, action):
    api = HypervisorAPI(vm.dir / "api.sock")
    try:
        api.request("PUT", f"/api/v1/vm.{action}")
        response = api.getresponse()
        body = response.read()
        if response.status != 204:
            raise RuntimeError(f"vm.{action} returned {response.status}: {body!r}")
    finally:
        api.close()


class GuestTier:
    def __init__(self, vm, reserve_bytes, min_grace_frac, wake_timeout, log):
        self.vm, self.reserve_bytes, self.log = vm, reserve_bytes, log
        self.min_grace_frac, self.wake_timeout = min_grace_frac, wake_timeout

    def _residency(self):
        return guest_residency(self.vm.pid, self.vm.ram_path)

    def idle(self, delay_s, turn):
        vm = self.vm
        started = time.monotonic()
        t0 = time.time()
        with (vm.dir.parent / "tier.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            before = self._residency()
            planned = before.get(0, 0)
            headroom = min(gpu_memory()["free_bytes"], reclaimable_bytes(1))
            paused = planned > 0 and headroom >= self.reserve_bytes + planned
            outcomes = {}
            if paused:
                vm_action(vm, "pause")
                outcomes = move_guest_pages(vm.pid, vm.ram_path, 0, 1)
            offloaded = self._residency()
            fcntl.flock(lock, fcntl.LOCK_UN)
            self.log({"kind": "demote", "turn": turn, "started_at": t0, "paused": paused,
                      "before": before, "after": offloaded, "page_status_counts": outcomes,
                      "hbm_headroom_bytes": headroom, "duration_ms": (time.monotonic() - started) * 1000})
            time.sleep(max(0, delay_s - (time.monotonic() - started)))

            wake = time.monotonic()
            wake_t = time.time()
            outcomes = Counter()
            if paused:
                while True:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    on_hbm = self._residency().get(1, 0)
                    reserve = int((meminfo(NODE_MEMINFO.format(0))["MemTotal"] << 10) * self.min_grace_frac)
                    if on_hbm and reclaimable_bytes(0) >= reserve + on_hbm:
                        outcomes.update(move_guest_pages(vm.pid, vm.ram_path, 1, 0))
                    restored = self._residency()
                    if restored.get(1, 0) == 0:
                        vm_action(vm, "resume")
                        fcntl.flock(lock, fcntl.LOCK_UN)
                        break
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    if time.monotonic() - wake >= self.wake_timeout:
                        self.log({"kind": "restore_timeout", "turn": turn, "started_at": wake_t,
                                  "after": restored, "page_status_counts": dict(outcomes)})
                        raise TimeoutError("guest RAM still resident on HBM at wake deadline")
                    time.sleep(min(1, max(0, self.wake_timeout - (time.monotonic() - wake))))
            else:
                restored = self._residency()
        vm.request({"op": "ping"}, timeout=5)
        self.log({"kind": "wake", "turn": turn, "started_at": wake_t, "paused": paused,
                  "before": offloaded, "after": restored, "page_status_counts": dict(outcomes),
                  "duration_ms": (time.monotonic() - wake) * 1000})
        return wake_t
