#!/bin/bash
#SBATCH -p gh
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 72
#SBATCH -t 08:00:00
#SBATCH -A ASC26114
#SBATCH -o /work/11863/jc9/vista/memtier-emu/logs/%x_%j.out
# One GB10-emulation cell. Submit with vista/submit_cell.sh, or:
#   sbatch -J emu-<cell> --export=ALL,ARM=..,KV_GIB=..,.. vista/cell.slurm
[[ ${PLAN_ENV:-0} == 1 ]] && source $WORK/memtier-emu/vista/plan_env.sh
bash $WORK/memtier-emu/vista/run_arm.sh ${ARM:?} ${N:-16} ${JOBS:-}
