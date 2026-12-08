#!/usr/bin/env python3
"""Build a reusable ext4 boot image for the results replay guest."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / 'scripts'))
from build_results_microvm_replay import make_disk
from prepare_microvm_environments import docker_command

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output', type=Path, default=ROOT / 'results-environment-preparation/shared-boot/disk-py312.ext4')
parser.add_argument('--spare-mib', type=int, default=512,
                    help='free filesystem space in MiB (default: 512)')
args = parser.parse_args()
args.output.parent.mkdir(parents=True, exist_ok=True)
if args.output.exists():
    parser.error(f'output exists: {args.output}')
docker = docker_command()
image = 'results-replay/shared-boot:bookworm'
subprocess.run([*docker, 'build', '-f', str(ROOT / 'Dockerfile.shared-microvm'), '-t', image, str(ROOT)], check=True)
with TemporaryDirectory() as temp:
    manifest = Path(temp) / 'manifest.json'
    manifest.write_text(json.dumps({'session': 'unconfigured', 'trace_id': 'unconfigured',
                                    'events': [], 'runtime': {'workdir': '/work',
                                                             'python': '/usr/local/bin/python3'}}))
    make_disk(image, manifest, args.output, args.spare_mib, docker)
print(args.output)
