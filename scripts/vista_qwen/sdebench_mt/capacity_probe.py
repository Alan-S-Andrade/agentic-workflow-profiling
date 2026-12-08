"""Physical memory snapshots and an on-node, reversible migration preflight."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import time

from sdebench_mt.guest_tier import GuestTier, gpu_memory, guest_residency, NODE_MEMINFO
from sdebench_mt.metrics import meminfo
from sdebench_mt.vmm import MicroVM


def physical_memory():
    return {"t": time.time(), "gpu_memory": gpu_memory(),
            "node": {node: meminfo(NODE_MEMINFO.format(node)) for node in (0, 1)}}


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("memory")
    manifest = modes.add_parser("manifest")
    for arg in ["ids", "instances", "agent", "baseline", "checkpoint", "images", "log"]:
        manifest.add_argument(arg, type=Path)
    manifest.add_argument("weight")
    manifest.add_argument("kv_dtype")
    manifest.add_argument("kv_bytes", type=int)
    manifest.add_argument("context", type=int)
    manifest.add_argument("max_seqs", type=int)
    preflight = modes.add_parser("preflight")
    preflight.add_argument("image", type=Path)
    preflight.add_argument("vm_dir", type=Path)
    preflight.add_argument("mem_mb", type=int)
    preflight.add_argument("cpuset")
    preflight.add_argument("reserve_gib", type=float)
    preflight.add_argument("min_grace_frac", type=float)
    preflight.add_argument("wake_timeout", type=float)
    args = parser.parse_args()
    if args.mode == "memory":
        print(json.dumps(physical_memory()))
        return
    if args.mode == "manifest":
        log = args.log.read_text(errors="replace")
        tokens = re.findall(r"GPU KV cache size:\s*([\d,]+) tokens", log)
        if not tokens:
            parser.error("vLLM log has no effective GPU KV token capacity")
        def checkpoint_files(path):
            return {name: file_sha(path / name) for name in
                    ("config.json", "model.safetensors.index.json", "generation_config.json", "tokenizer.json")
                    if (path / name).is_file()}

        # Images are large; record path, size and mtime rather than reread them at every setting.
        images = {}
        for iid in args.ids.read_text().split():
            path = args.images / f"{iid}.ext4"
            st = path.stat()
            images[iid] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        print(json.dumps({"weight": args.weight, "kv_dtype": args.kv_dtype,
                          "kv_bytes": args.kv_bytes, "kv_tokens": int(tokens[-1].replace(",", "")),
                          "context": args.context, "max_seqs": args.max_seqs,
                          "instances_sha256": file_sha(args.instances), "agent_sha256": file_sha(args.agent),
                          "baseline_files": checkpoint_files(args.baseline),
                          "checkpoint_files": checkpoint_files(args.checkpoint),
                          "image_metadata": images}, indent=2))
        return

    events = []

    def log(event):
        events.append(event)
        print(json.dumps(event), flush=True)

    vm = MicroVM("tier-probe", args.image, args.vm_dir, mem_mb=args.mem_mb, cpuset=args.cpuset,
                 mem_node=0, track_ram=True)
    canary = os.urandom(16).hex()
    try:
        vm.start()
        vm.write_file("/dev/shm/vista-tier-canary", canary)
        start = guest_residency(vm.pid, vm.ram_path)
        if not start.get(0) or start.get(1):
            parser.error(f"expected guest RAM to start in Grace memory, measured {start}")
        GuestTier(vm, int(args.reserve_gib * (1 << 30)), args.min_grace_frac,
                  args.wake_timeout, log).idle(1, 0)
        demote, wake = events
        before, after = demote["before"], demote["after"]
        if (after.get(1, 0) <= before.get(1, 0) or after.get(0, 0) >= before.get(0, 0)
                or wake["after"].get(1, 0)):
            parser.error("migration did not verify a Grace release, HBM gain, and zero remaining HBM on restore")
        result = vm.exec("cat /dev/shm/vista-tier-canary", timeout=5)
        if result["exit_status"] or result["stdout"] != canary:
            parser.error("guest volatile-state canary changed across pause/migrate/resume")
    finally:
        vm.stop()


if __name__ == "__main__":
    main()
