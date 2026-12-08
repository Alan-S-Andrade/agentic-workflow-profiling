#!/usr/bin/env bash
#SBATCH -J vista-capacity
#SBATCH -p gh
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 72
#SBATCH -t 24:00:00
#SBATCH -A ASC26114
#SBATCH -o vista-capacity-%j.out
set -euo pipefail
trap 'echo "Job failed at line $LINENO (exit $?)" >&2' ERR

if (( $# < 4 || $# > 6 )); then
  echo "Usage: bash slurm/submit_capacity.sh OUT N KV_GIB WEIGHT [KV_DTYPE] [TIER]" >&2
  exit 2
fi

# Submit from vista_qwen, or set VISTA_QWEN_ROOT.
cd "${VISTA_QWEN_ROOT:-${SLURM_SUBMIT_DIR:-$PWD}}"
root=$PWD
echo "Starting capacity job ${SLURM_JOB_ID:-local} in $root"
run=${1:?Usage: sbatch slurm/capacity.slurm OUT N KV_GIB WEIGHT [KV_DTYPE] [TIER]}
tenants=${2:?missing tenant count}
kv_gib=${3:?missing KV budget in GiB}
weight=${4:?missing weight format: bf16, fp8, awq or gptq}
kv_dtype=${5:-auto}
tier=${6:-grace}
[[ $tenants =~ ^[1-9][0-9]*$ && $kv_gib =~ ^[1-9][0-9]*$ ]] || exit 2
[[ $kv_dtype == auto || $kv_dtype == fp8 ]] || exit 2
[[ $tier == grace || $tier == hbm ]] || exit 2
kv_bytes=$((kv_gib << 30))

shared=${SHARED:-$root}
python=${PYTHON:-$root/env/venv/bin/python}
sif=${SIF:-$shared/containers/vllm-openai-v0.30.0.sif}
baseline=$(realpath "${BASELINE_CHECKPOINT:-$shared/models/Qwen3.8-27B}")
checkpoint=$(realpath "${CHECKPOINT:-$baseline}")
quant=()
case $weight in
  bf16) [[ $checkpoint == "$baseline" ]] || { echo "BF16 requires the original checkpoint" >&2; exit 2; } ;;
  fp8) quant=(--quantization fp8) ;;
  awq|gptq)
    [[ $checkpoint != "$baseline" ]] || { echo "$weight requires a derived CHECKPOINT" >&2; exit 2; }
    quant=(--quantization "$weight") ;;
  *) echo "Unknown weight format $weight" >&2; exit 2 ;;
esac

ids=$(realpath "${IDS:-$root/configs/instances_ok.txt}")
instances=$(realpath "${INSTANCES:-$root/configs/instances.jsonl}")
images=$(realpath "${SOURCE_IMAGES:-$root/vm/images}")
vm_cpus=${VM_CPUSET:-8-71}
vm_mb=${VM_MEM_MB:-4096}
grace_frac=${MIN_MEM_FRAC:-0.10}
reserve=${HBM_RESERVE_GIB:-4}
wake_timeout=${WAKE_TIMEOUT_S:-60}
session_timeout=${SESSION_TIMEOUT_S:-32400}
context=${MAX_MODEL_LEN:-32768}
max_seqs=${MAX_NUM_SEQS:-64}
port=${VLLM_PORT:-8000}
export VLLM_URL=http://127.0.0.1:$port
export CLOUD_HYPERVISOR_BIN=${CLOUD_HYPERVISOR_BIN:-$root/vm/bin/cloud-hypervisor}
export MICROVM_KERNEL=${MICROVM_KERNEL:-$root/vm/kernel/Image}

module load tacc-apptainer
[[ -x $python && -s $sif && -x $CLOUD_HYPERVISOR_BIN && -s $MICROVM_KERNEL ]] || {
  echo "Stage pinned runtime assets with setup_assets.sh and ghconfig.md" >&2; exit 1;
}
[[ -r /dev/kvm && -w /dev/kvm && -r /sys/devices/system/node/node1/meminfo ]] || {
  echo "A GH200 with KVM and host-visible HBM NUMA memory is required" >&2; exit 1;
}
"$python" - "$baseline" "$checkpoint" "$ids" "$instances" "$images" <<'PY'
import json
from pathlib import Path
import sys

baseline, checkpoint, ids, instances, images = sys.argv[1:]
base_config = json.loads((Path(baseline) / "config.json").read_text())
config = json.loads((Path(checkpoint) / "config.json").read_text())
if base_config.get("quantization_config") or (
    base_config.get("dtype", base_config.get("torch_dtype")) not in ("bfloat16", None)
):
    sys.exit("BASELINE_CHECKPOINT must be the original BF16 checkpoint")
for key in ("architectures", "model_type", "hidden_size", "num_hidden_layers", "num_attention_heads",
            "num_key_value_heads", "vocab_size"):
    ref_value = base_config.get(key, base_config.get("text_config", {}).get(key))
    value = config.get(key, config.get("text_config", {}).get(key))
    if value != ref_value:
        sys.exit(f"Checkpoint differs from the reference {key}")
selected = Path(ids).read_text().split()
known = {json.loads(line)["instance_id"] for line in Path(instances).read_text().splitlines() if line.strip()}
if (not selected or len(set(selected)) != len(selected)
        or any(len(line.split()) > 1 for line in Path(ids).read_text().splitlines())):
    sys.exit("IDS must list one unique benchmark instance per line")
for iid in selected:
    image = Path(images) / f"{iid}.ext4"
    if iid not in known or not image.is_file() or not image.stat().st_size:
        sys.exit(f"Missing instance metadata or ext4 for {iid}")
PY

mkdir -p "$(dirname "$run")"
mkdir "$run"
run=$(realpath "$run")
export VLLM_OUT=$run
scratch=$(mktemp -d "/tmp/vq.${SLURM_JOB_ID:-local}.XXXXXX")
server_pid= driver_pid=
stop_group() {
  local pid=$1
  [[ -n $pid ]] || return 0
  kill -TERM -- "-$pid" 2>/dev/null || return 0
  for _ in {1..20}; do
    kill -0 -- "-$pid" 2>/dev/null || break
    sleep 0.5
  done
  kill -KILL -- "-$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}
cleanup() {
  stop_group "$driver_pid"
  stop_group "$server_pid"
  [[ -n $scratch ]] && rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

mkdir "$scratch/images" "$scratch/v" "$scratch/cache"
if [[ ${STAGE_IMAGES:-1} == 1 ]]; then
  while IFS= read -r iid || [[ -n $iid ]]; do
    [[ -n $iid ]] || continue
    numactl --membind=0 cp --sparse=always --preserve=timestamps "$images/$iid.ext4" "$scratch/images/"
  done < "$ids"
  images="$scratch/images"
fi
cp "$ids" "$run/ids.txt"
"$python" configs/make_mini_config.py "$port" "$run/agent.yaml" "$session_timeout"
nvidia-smi -L > "$run/gpu.txt"
numactl --hardware > "$run/numa.txt"
scontrol show job "${SLURM_JOB_ID}" > "$run/slurm.txt"
"$python" -m sdebench_mt.capacity_probe memory > "$run/before_server.json"
if curl --max-time 2 -sS "$VLLM_URL/health" >/dev/null 2>&1; then
  echo "Another server is already using port $port" >&2
  exit 1
fi

server=(taskset -c "${VLLM_CPUS:-0-7}" numactl --preferred=0 apptainer exec --nv --cleanenv
  --bind "$baseline:/baseline:ro" --bind "$checkpoint:/model:ro" --bind "$scratch/cache:/cache"
  --env HF_HUB_OFFLINE=1,HOME=/cache,VLLM_CACHE_ROOT=/cache/vllm,XDG_CACHE_HOME=/cache,TRITON_CACHE_DIR=/cache/triton
  "$sif" vllm serve /model --tokenizer /baseline --generation-config /baseline
  --served-model-name qwen3.8-27b --host 127.0.0.1 --port "$port"
  --dtype bfloat16 --kv-cache-dtype "$kv_dtype" --kv-cache-memory-bytes "$kv_bytes"
  --max-model-len "$context" --max-num-seqs "$max_seqs" --enforce-eager
  --enable-prefix-caching --enable-prompt-tokens-details --reasoning-parser qwen3
  --enable-auto-tool-choice --tool-call-parser qwen3_xml --limit-mm-per-prompt '{"image":0,"video":0}'
  "${quant[@]}")
printf '%q ' "${server[@]}" > "$run/vllm.command"
setsid "${server[@]}" > "$run/vllm.log" 2>&1 &
server_pid=$!
echo "$server_pid" > "$run/vllm.pid"
end=$((SECONDS + ${HEALTH_TIMEOUT_S:-1800}))
while ! curl --max-time 2 -fsS "$VLLM_URL/health" >/dev/null 2>&1; do
  if ! kill -0 "$server_pid" 2>/dev/null || (( SECONDS >= end )); then
    tail -60 "$run/vllm.log" >&2
    exit 1
  fi
  sleep 3
done
"$python" -m sdebench_mt.capacity_probe memory > "$run/server_ready.json"
"$python" -m sdebench_mt.capacity_probe manifest "$run/ids.txt" "$instances" "$run/agent.yaml" \
  "$baseline" "$checkpoint" "$images" "$run/vllm.log" "$weight" "$kv_dtype" "$kv_bytes" "$context" "$max_seqs" \
  > "$run/cell.json"

if [[ $tier == hbm ]]; then
  first=$(awk 'NF {print $1; exit}' "$run/ids.txt")
  numactl --membind=0 "$python" -m sdebench_mt.capacity_probe preflight \
    "$images/$first.ext4" "$scratch/v" "$vm_mb" "$vm_cpus" "$reserve" "$grace_frac" "$wake_timeout" \
    > "$run/preflight.jsonl"
fi
if [[ ${PREFLIGHT_ONLY:-0} == 1 ]]; then
  exit 0
fi
cohort_size=$(wc -w < "$run/ids.txt")
jobs=${JOBS:-$((tenants > cohort_size ? tenants : cohort_size))}
setsid numactl --membind=0 "$python" -m sdebench_mt.driver --capacity-run \
  --tenants "$tenants" --jobs "$jobs" --ids "$run/ids.txt" --instances "$instances" \
  --agent-config "$run/agent.yaml" --out "$run" --images "$images" --vm-dir "$scratch/v" \
  --vm-cpuset "$vm_cpus" --vm-mem-node 0 --vm-mem-mb "$vm_mb" --min-mem-frac "$grace_frac" \
  --idle-min-s "${IDLE_MIN_S:-180}" --idle-max-s "${IDLE_MAX_S:-300}" --session-timeout-s "$session_timeout" \
  --admission-timeout-s "${ADMISSION_TIMEOUT_S:-600}" --wake-timeout-s "$wake_timeout" --hbm-reserve-gib "$reserve" \
  --stagger-s "${STAGGER_S:-1}" --seed "${EXPERIMENT_SEED:-41237}" --sample-s "${SAMPLE_S:-2}" --tier "$tier" &
driver_pid=$!
while kill -0 "$driver_pid" 2>/dev/null; do
  if ! kill -0 "$server_pid" 2>/dev/null; then
    echo "vLLM exited during the workload" >&2
    exit 1
  fi
  sleep 5
done
wait "$driver_pid"
driver_pid=
stop_group "$server_pid"
server_pid=
"$python" -m sdebench_mt.capacity_probe memory > "$run/after_server.json"
touch "$run/complete"
