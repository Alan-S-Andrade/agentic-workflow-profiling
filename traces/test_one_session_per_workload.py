#!/usr/bin/env python3
"""Run test_replay.py for one randomly selected catalog session per workload."""
import argparse
import json
import random
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seed', type=int, default=0, help='random seed for repeatable selection')
    p.add_argument('--inference-endpoint', default='http://127.0.0.1:18080/v1/inference')
    p.add_argument('--kernel', type=Path, default=Path('/tmp/results-vm-test-20261207/vmlinuz'))
    p.add_argument('--initramfs', type=Path, default=Path('/boot/initrd.img-5.15.0-204-generic'))
    p.add_argument('--output', type=Path, default=ROOT / 'replay-one-per-workload.json')
    p.add_argument('--runs-dir', type=Path, default=ROOT / 'replay-one-per-workload-runs')
    p.add_argument('--timeout', type=float, default=3600)
    p.add_argument('--skip-enterprise', action='store_true',
                   help='select the five workloads with shared guest adapters')
    p.add_argument('--shared-boot', type=Path,
                   default=ROOT / 'results-environment-preparation/shared-boot/disk-py312.ext4')
    p.add_argument('--writable-mib', type=int, default=16384)
    p.add_argument('--discard-vm-disks', action='store_true',
                   help='keep logs and reports while removing private guest disks')
    args = p.parse_args()
    rows = json.loads((ROOT / 'results-inference-catalog/inventory.json').read_text())
    groups = defaultdict(list)
    for row in rows:
        if args.skip_enterprise and row['workload'] == 'EnterpriseOps-Gym':
            continue
        groups[row['workload']].append(row['session'])
    rng = random.Random(args.seed)
    selected = [rng.choice(sorted(groups[name])) for name in sorted(groups)]
    print('\n'.join(selected), flush=True)
    command = [sys.executable, str(ROOT / 'test_replay.py'), '--microvm',
               '--inference-endpoint', args.inference_endpoint, '--kernel', str(args.kernel),
               '--initramfs', str(args.initramfs), '--output', str(args.output),
               '--runs-dir', str(args.runs_dir), '--timeout', str(args.timeout)]
    command += ['--shared-boot', str(args.shared_boot)]
    command += ['--writable-mib', str(args.writable_mib)]
    if args.discard_vm_disks:
        command += ['--discard-vm-disks']
    for session in selected:
        command.extend(['--session', session])
    return subprocess.call(command)

if __name__ == '__main__':
    sys.exit(main())
