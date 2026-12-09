#!/usr/bin/env bash
# Local equivalent of slurm/sweep.slurm: one vLLM server for every N.
source "$(dirname "$0")/common.sh"
check_host
new_run sweep
start_server "$RUN"
for n in ${NS:-1 2 4 8 16 32}; do
  jobs=${JOBS_PER_N:-$(( n < 8 ? 8 : 2*n ))}
  echo "N=$n jobs=$jobs"
  run_driver "$n" "$jobs" "$RUN/N$n"
done
"$PYTHON" sdebench_mt/analyze.py "$RUN"
