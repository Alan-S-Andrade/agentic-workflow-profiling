#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENDPOINT="${RESULTS_INFERENCE_ENDPOINT:-http://127.0.0.1:18080/v1/inference}"
REPORT="${MICROVM_REPLAY_REPORT:-${SCRIPT_DIR}/replay-all-microvm-report.json}"
RUNS_DIR="${MICROVM_REPLAY_RUNS_DIR:-${SCRIPT_DIR}/replay-all-microvm-runs}"
KERNEL="${MICROVM_KERNEL:-/tmp/results-vm-test-20261207/vmlinuz}"
INITRAMFS="${MICROVM_INITRAMFS:-/boot/initrd.img-5.15.0-204-generic}"
SHARED_BOOT="${MICROVM_SHARED_BOOT:-${SCRIPT_DIR}/results-environment-preparation/shared-boot/disk-py312.ext4}"
TIMEOUT="${MICROVM_REPLAY_TIMEOUT:-3600}"

python3 - "$ENDPOINT" <<'PY'
import sys
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

endpoint = sys.argv[1]
parts = urlsplit(endpoint)
if parts.scheme not in ("http", "https") or not parts.netloc or parts.path != "/v1/inference":
    raise SystemExit("inference endpoint must be an HTTP(S) URL ending in /v1/inference")
health = urlunsplit((parts.scheme, parts.netloc, "/healthz", "", ""))
try:
    with urlopen(health, timeout=5) as response:
        print(f"Inference server health: {response.read().decode().strip()}")
except (OSError, URLError) as exc:
    raise SystemExit(f"Inference server is unavailable at {health}: {exc}")
PY

if [[ ! -r "$KERNEL" ]]; then
  echo "Kernel is not readable: $KERNEL (set MICROVM_KERNEL)" >&2
  exit 2
fi
if [[ ! -r "$INITRAMFS" ]]; then
  echo "Initramfs is not readable: $INITRAMFS (set MICROVM_INITRAMFS)" >&2
  exit 2
fi
if [[ ! -r "$SHARED_BOOT" ]]; then
  echo "Shared boot image is not readable: $SHARED_BOOT (set MICROVM_SHARED_BOOT)" >&2
  exit 2
fi

echo "Testing the five configured workloads with Cloud Hypervisor. Report: $REPORT"
echo "Private guest disks will be discarded after their logs and results are collected."
exec python3 "$SCRIPT_DIR/test_replay.py" \
  --microvm \
  --shared-boot "$SHARED_BOOT" \
  --discard-vm-disks \
  --workload DABstep \
  --workload harvey-labs \
  --workload mini-swe-agent \
  --workload tau2-bench \
  --workload terminal-bench \
  --inference-endpoint "$ENDPOINT" \
  --output "$REPORT" \
  --runs-dir "$RUNS_DIR" \
  --timeout "$TIMEOUT" \
  --kernel "$KERNEL" \
  --initramfs "$INITRAMFS" \
  "$@"
