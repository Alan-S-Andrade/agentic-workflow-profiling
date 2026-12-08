#!/bin/bash
#SBATCH -p gh
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 72
#SBATCH -t 08:00:00
#SBATCH -A ASC26114
#SBATCH -o %x_%j.out
# One GB10-emulation cell. Submit from this directory, for example:
#   sbatch -J kv24 --export=ALL,ARM=static,KV_GIB=24 cell.slurm
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ ${PLAN_ENV:-0} == 1 ]]; then
  source "${PLAN_ENV_FILE:-$SCRIPT_DIR/plan_env.sh}"
fi
bash "$SCRIPT_DIR/run_arm.sh" ${ARM:?set ARM=static or ARM=elastic} ${N:-16} ${JOBS:-}
