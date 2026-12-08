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
set -euo pipefail
trap 'echo "Startup failed at line $LINENO (exit $?)" >&2' ERR
# Slurm copies this file into its spool directory; use the submission directory.
SCRIPT_DIR=${VISTA_QWEN_ROOT:-${SLURM_SUBMIT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}}
cd "$SCRIPT_DIR"
[[ -f run_arm.sh ]] || { echo "Set VISTA_QWEN_ROOT to the vista_qwen directory" >&2; exit 1; }
echo "Starting job ${SLURM_JOB_ID:-local} in $PWD"
if [[ ${PLAN_ENV:-0} == 1 ]]; then
  source "${PLAN_ENV_FILE:-$SCRIPT_DIR/plan_env.sh}"
fi
bash ./run_arm.sh "${ARM:?set ARM=static or ARM=elastic}" "${N:-16}" "${JOBS:-}"
