#!/usr/bin/env bash
# Validate on the login node before requesting a GH200 allocation.
set -euo pipefail
if (( $# < 4 || $# > 6 )); then
  echo "Usage: bash slurm/submit_capacity.sh OUT N KV_GIB WEIGHT [KV_DTYPE] [TIER]" >&2
  echo "Example: bash slurm/submit_capacity.sh runs/grace-4-r1 4 24 bf16" >&2
  exit 2
fi
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
[[ -n $1 && ! -e $1 ]] || { echo "OUT must be a new directory" >&2; exit 2; }
[[ $2 =~ ^[1-9][0-9]*$ && $3 =~ ^[1-9][0-9]*$ ]] || {
  echo "N and KV_GIB must be positive integers" >&2; exit 2;
}
case $4 in bf16|fp8|awq|gptq) ;; *) echo "Invalid WEIGHT: $4" >&2; exit 2 ;; esac
case ${5:-auto} in auto|fp8) ;; *) echo "Invalid KV_DTYPE: $5" >&2; exit 2 ;; esac
case ${6:-grace} in grace|hbm) ;; *) echo "Invalid TIER: $6" >&2; exit 2 ;; esac
export VISTA_QWEN_ROOT=$root
exec sbatch --chdir="$root" "$root/slurm/capacity.slurm" "$@"
