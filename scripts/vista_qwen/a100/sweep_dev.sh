#!/usr/bin/env bash
# Local equivalent of slurm/sweep_dev.slurm: a fresh vLLM server for one N.
# Usage: N=4 JOBS=8 SWEEP_ID=my-run bash a100/sweep_dev.sh
source "$(dirname "$0")/common.sh"
check_host
n=${N:?Set N to the tenant count}
jobs=${JOBS:-$((2*n))}
RUN=${RUN:-$MT/runs/a100-sweep-dev-${SWEEP_ID:-$(date -u +%Y%m%d-%H%M%S)}/N$n}
new_run sweep-dev
start_server "$RUN"
run_driver "$n" "$jobs" "$RUN"
"$PYTHON" sdebench_mt/analyze.py "$(dirname "$RUN")"
