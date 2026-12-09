#!/usr/bin/env bash
# Local equivalent of slurm/simple_mini_swe.slurm.
source "$(dirname "$0")/common.sh"
check_host
new_run simple
start_server "$RUN"
run_driver "${N:-4}" "${JOBS:-$((2 * ${N:-4}))}" "$RUN/N${N:-4}"
"$PYTHON" sdebench_mt/analyze.py "$RUN"
