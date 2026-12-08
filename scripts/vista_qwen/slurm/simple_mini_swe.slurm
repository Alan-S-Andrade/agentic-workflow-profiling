#!/usr/bin/env bash
# One Vista GH200 run: ordinary vLLM on the H100, mini-SWE tenants in Grace-backed microVMs.
# Submit from vista_qwen/: sbatch --export=ALL,N=4,JOBS=8 slurm/simple_mini_swe.slurm
# Runtime assets must already be staged by setup_assets.sh.
# Optional overrides: MODEL_DIR, MODEL, SIF, VLLM_PORT, VLLM_CPUS, VM_CPUSET,
#                     VM_MEM_MB, MAX_MODEL_LEN, GPU_UTIL, MAX_NUM_SEQS.
#SBATCH --nice=100
#SBATCH -J mini-swe-simple
#SBATCH -p gh
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 72
#SBATCH -t 08:00:00
#SBATCH -A ASC26114
#SBATCH -o mini-swe-simple-%j.out
set -euo pipefail
trap 'echo "Job failed at line $LINENO (exit $?)" >&2' ERR

MT=${VISTA_QWEN_ROOT:-${SLURM_SUBMIT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}}
cd "$MT"
MT=$PWD
[[ -f sdebench_mt/driver.py ]] || { echo "Set VISTA_QWEN_ROOT to the vista_qwen directory" >&2; exit 1; }
echo "Starting job ${SLURM_JOB_ID:-local} in $MT"
export MT
export SHARED=${SHARED:-$MT}
export MODEL=${MODEL:-Qwen3.8-27B-FP8}
export MODEL_DIR=${MODEL_DIR:-$SHARED/models}
export SIF=${SIF:-$SHARED/containers/vllm-openai-v0.30.0.sif}
export VLLM_PORT=${VLLM_PORT:-8000}
export VLLM_CPUS=${VLLM_CPUS:-0-7}
export VM_CPUSET=${VM_CPUSET:-8-71}
export IMAGES_DIR=${IMAGES_DIR:-/tmp/${USER}-mini-swe-images-${SLURM_JOB_ID}}
export RUN=${RUN:-$MT/runs/mini-swe-${SLURM_JOB_ID}}
N=${N:-4}
JOBS=${JOBS:-$((2 * N))}

module load tacc-apptainer
PYTHON=${PYTHON:-$MT/env/venv/bin/python}
[[ -x $PYTHON ]] || { echo "Python environment missing: $PYTHON (run setup_assets.sh first)" >&2; exit 1; }
[[ -s $SIF ]] || { echo "vLLM container missing: $SIF (run setup_assets.sh first)" >&2; exit 1; }
[[ -d $MODEL_DIR/$MODEL ]] || { echo "Model directory missing: $MODEL_DIR/$MODEL" >&2; exit 1; }
[[ -x $MT/vm/bin/cloud-hypervisor && -s $MT/vm/kernel/Image ]] || {
  echo "Cloud Hypervisor or ARM64 guest kernel missing; run setup_assets.sh first." >&2; exit 1;
}
[[ -r /dev/kvm && -w /dev/kvm ]] || { echo "Vista node needs readable and writable /dev/kvm." >&2; exit 1; }

mkdir -p "$RUN" "$IMAGES_DIR" /tmp/"$USER-vllm-cache"
export CLOUD_HYPERVISOR_BIN=$MT/vm/bin/cloud-hypervisor
export MICROVM_KERNEL=$MT/vm/kernel/Image
export VLLM_URL=http://127.0.0.1:$VLLM_PORT

echo "Staging task images in Grace memory at $IMAGES_DIR"
while IFS= read -r instance; do
  [[ -n $instance ]] || continue
  if [[ ! -s $IMAGES_DIR/$instance.ext4 ]]; then
    numactl --membind=0 cp --sparse=always "$MT/vm/images/$instance.ext4" "$IMAGES_DIR/"
  fi
done < configs/instances_ok.txt
export IMAGES_DIR

"$PYTHON" configs/make_mini_config.py "$VLLM_PORT" "$RUN/agent.yaml"

echo "Starting standard vLLM; weights and KV cache use HBM, no memtier plugin or CPU KV offload."
taskset -c "$VLLM_CPUS" numactl --preferred=1 apptainer exec --nv --cleanenv \
  --bind "$MODEL_DIR:/models" \
  --bind "/tmp/$USER-vllm-cache:/cache" \
  --env HF_HUB_OFFLINE=1,HOME=/cache,VLLM_CACHE_ROOT=/cache/vllm,XDG_CACHE_HOME=/cache,TRITON_CACHE_DIR=/cache/triton,TORCHINDUCTOR_CACHE_DIR=/cache/inductor \
  "$SIF" vllm serve "/models/$MODEL" \
    --served-model-name qwen3.8-27b --host 127.0.0.1 --port "$VLLM_PORT" \
    --max-model-len "${MAX_MODEL_LEN:-32768}" --kv-cache-dtype fp8 \
    --gpu-memory-utilization "${GPU_UTIL:-0.85}" \
    --enable-prefix-caching --reasoning-parser qwen3 \
    --enable-auto-tool-choice --tool-call-parser qwen3_xml \
    --limit-mm-per-prompt '{"image":0,"video":0}' \
    --max-num-seqs "${MAX_NUM_SEQS:-64}" \
    > "$RUN/vllm.log" 2>&1 &
VLLM_PID=$!
echo "$VLLM_PID" > "$RUN/vllm.pid"
cleanup() {
  kill "$DRIVER_PID" 2>/dev/null || true
  kill "$VLLM_PID" 2>/dev/null || true
  wait "$DRIVER_PID" 2>/dev/null || true
  wait "$VLLM_PID" 2>/dev/null || true
}
DRIVER_PID=
trap cleanup EXIT INT TERM

healthy=0
for _ in $(seq 1 360); do
  if curl -fsS "$VLLM_URL/health" >/dev/null; then healthy=1; break; fi
  kill -0 "$VLLM_PID" 2>/dev/null || { tail -80 "$RUN/vllm.log"; exit 1; }
  sleep 5
done
(( healthy == 1 )) || { echo "vLLM health timeout" >&2; tail -80 "$RUN/vllm.log"; exit 1; }

echo "vLLM ready; starting $N tenants for $JOBS task runs."
nvidia-smi
numactl --membind=0 "$PYTHON" sdebench_mt/driver.py \
  --tenants "$N" --jobs "$JOBS" --out "$RUN" --agent-config "$RUN/agent.yaml" \
  --images "$IMAGES_DIR" --vm-cpuset "$VM_CPUSET" --vm-mem-node 0 \
  --vm-mem-mb "${VM_MEM_MB:-4096}" --min-mem-frac "${MIN_MEM_FRAC:-0.10}" &
DRIVER_PID=$!
wait "$DRIVER_PID"
DRIVER_PID=
"$PYTHON" sdebench_mt/analyze.py "$RUN" || true
echo "Run complete: $RUN"
