#!/usr/bin/env bash
# Local KVM/Cloud Hypervisor boot check (counterpart to slurm/probe.slurm).
source "$(dirname "$0")/common.sh"
check_host
"$PYTHON" - "$IDS" "$IMAGES_DIR" <<'PY'
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from sdebench_mt.vmm import MicroVM

iid = Path(sys.argv[1]).read_text().split()[0]
with TemporaryDirectory(prefix="a100-probe-") as work:
    vm = MicroVM("probe", Path(sys.argv[2]) / f"{iid}.ext4", work, vcpus=2,
                 mem_mb=2048)
    try:
        vm.start()
        result = vm.exec("uname -m; echo probe-ok", cwd="/")
        print(result["stdout"])
        if result["exit_status"] or "x86_64" not in result["stdout"]:
            raise RuntimeError(f"Unexpected guest result: {result}")
    finally:
        vm.stop()
PY
