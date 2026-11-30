"""Checkpoint and restore a node 1 Cloud Hypervisor sandbox."""
import errno
import fcntl
import json
import os
import shutil
import struct
import subprocess
import time

from microvm_lru_tiering import residency


def normalize_kvm_clock(checkpoint):
    """Clear realtime flags if this x86 KVM driver rejects them."""
    if os.uname().machine != "x86_64":
        return False
    state = checkpoint / "state.json"
    snapshot = json.loads(state.read_text())
    vm_state = json.loads(snapshot["snapshot_data"]["state"])
    clock = (vm_state.get("clock") or {}).get("Kvm")
    if clock is None or len(clock) != 48 or not int.from_bytes(bytes(clock[8:12]), "little"):
        return False
    with open("/dev/kvm", "rb+") as device:
        probe_vm = fcntl.ioctl(device, 0xAE01, 0)  # KVM_CREATE_VM
        try:
            try:
                # KVM_SET_CLOCK with a current realtime timestamp on an empty VM.
                fcntl.ioctl(probe_vm, 0x4030AE7B, struct.pack("<QI4xQ24x", 0, 4, time.time_ns()))
                return False
            except OSError as exc:
                if exc.errno != errno.EINVAL:
                    raise
                fcntl.ioctl(probe_vm, 0x4030AE7B, bytes(48))
        finally:
            os.close(probe_vm)
    clock[8:12] = [0] * 4
    snapshot["snapshot_data"]["state"] = json.dumps(vm_state)
    backup = checkpoint / "state-original.json"
    if not backup.exists():
        shutil.copy2(state, backup)
    temporary = checkpoint / "state-compatible.json"
    with open(temporary, "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        json.dump(snapshot, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, state)
    return True


def api(vm, action, payload=None, timeout=10):
    command = ["curl", "--fail-with-body", "--silent", "--show-error", "--max-time", str(timeout),
               "--unix-socket", str(vm.runtime_dir / "api.sock"),
               "-X", "GET" if action == "info" else "PUT"]
    if payload is not None:
        command += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    try:
        return subprocess.check_output([*command, f"http://localhost/api/v1/vm.{action}"],
                                       text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        if action == "info":
            raise
        raise RuntimeError(f"Cloud Hypervisor {action} failed: {exc.stdout.strip()} "
                           f"{exc.stderr.strip()}") from exc


def spill_to_disk(vm, checkpoint, timeout):
    """Persist a paused node 1 VM before releasing its original process."""
    if (vm.cgroup / "cpuset.mems.effective").read_text().strip() != "1":
        raise RuntimeError("disk tier only accepts VMs bound to node 1")
    if shutil.disk_usage(checkpoint.parent).free < (vm.memory_ceiling_mib + 1024) * 2**20:
        raise RuntimeError("checkpoint volume lacks space for the configured guest RAM")
    filesystem = subprocess.check_output(
        ["findmnt", "-n", "-T", str(checkpoint.parent), "-o", "FSTYPE"], text=True).strip()
    if filesystem in {"tmpfs", "ramfs"}:
        raise RuntimeError("checkpoint directory must be on disk")
    before = residency(vm.proc.pid)
    checkpoint.mkdir(mode=0o700)
    started = time.time()
    api(vm, "pause")
    api(vm, "snapshot", {"destination_url": checkpoint.resolve().as_uri()}, timeout)
    files = [path for path in checkpoint.iterdir() if path.is_file()]
    if not (checkpoint / "memory-ranges").is_file():
        raise RuntimeError("Cloud Hypervisor did not write the memory checkpoint")
    for path in files:
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    for directory_path in (checkpoint, checkpoint.parent):
        directory = os.open(directory_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    vm.stop()
    return {"spill_started_at": started, "spill_finished_at": time.time(),
            "resident_bytes_before_spill": before,
            "checkpoint_bytes": sum(path.stat().st_size for path in files),
            "checkpoint_allocated_bytes": sum(path.stat().st_blocks * 512 for path in files)}


def restore_to_node1(vm, checkpoint, cpus, timeout, *, generation=None):
    """Restore into a fresh VMM on node 1 and return it paused for verification."""
    started = time.time()
    clock_normalized = normalize_kvm_clock(checkpoint)
    vm.numa_node = 1
    vm.prepare_cgroup()
    socket = vm.runtime_dir / "api.sock"
    socket.unlink(missing_ok=True)
    suffix = "" if generation is None else f"-{generation:03d}"
    for console in {vm.vm_dir / "serial.log", vm.telemetry_path}:
        prior = console.with_name(f"{console.stem}-before-restore{suffix}.log")
        if console.exists() and not prior.exists():
            console.rename(prior)
    command = [*vm.reactive_command(cpus), "cloud-hypervisor", "--api-socket", f"path={socket}",
               "--restore", f"source_url={checkpoint.resolve().as_uri()},memory_restore_mode=copy"]
    log = vm.vm_dir / ("vmm-restore.stdout" if generation is None
                       else f"vmm-restore-{generation:03d}.stdout")
    with log.open("w") as stream:
        vm.proc = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if vm.done():
            raise RuntimeError(f"VM restore exited early; see {log}")
        try:
            state = json.loads(api(vm, "info", timeout=1))
        except subprocess.CalledProcessError:
            time.sleep(0.2)
            continue
        if state["state"].lower() == "paused":
            break
        time.sleep(0.2)
    else:
        raise RuntimeError(f"timed out restoring VM; see {log}")
    affinity = os.sched_getaffinity(vm.proc.pid)
    allowed = (vm.cgroup / "cpuset.mems.effective").read_text().strip()
    resident = residency(vm.proc.pid)
    if (affinity != set(cpus) or allowed != "1" or not resident.get(1)
            or resident[1] < 0.99 * sum(resident.values())):
        raise RuntimeError(f"unexpected restore placement: CPUs {sorted(affinity)}, memory {resident}")
    return {"restore_started_at": started, "restored_paused_at": time.time(),
            "legacy_kvm_clock_normalized": clock_normalized,
            "restored_pid": vm.proc.pid, "restored_cpu_affinity": sorted(affinity),
            "resident_bytes_after_restore": resident}
