#!/usr/bin/env bash
# Shared local A100 launcher. Source this from a100/*.sh.
set -euo pipefail
MT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$MT"
PYTHON=${PYTHON:-$MT/env/venv/bin/python}
MODEL_DIR=${MODEL_DIR:-$MT/models/Qwen3.8-27B}
IMAGE=${VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}
IDS=${IDS:-$MT/configs/instances_ok.txt}
INSTANCES=${INSTANCES:-$MT/configs/instances.jsonl}
IMAGES_DIR=${IMAGES_DIR:-$MT/vm/images}
VLLM_PORT=${VLLM_PORT:-8000}
export VLLM_URL=http://127.0.0.1:$VLLM_PORT
VM_MEM_NODE=${VM_MEM_NODE:-0}
GPU_ID=${GPU_ID:-0}
server_pid=
container_name=

die() { echo "A100 launcher: $*" >&2; exit 1; }

check_host() {
  [[ $(uname -m) == x86_64 ]] || die "This launcher expects x86_64."
  command -v docker >/dev/null || die "Docker is required for the vLLM container."
  command -v nvidia-smi >/dev/null || die "nvidia-smi is missing."
  nvidia-smi -i "$GPU_ID" --query-gpu=name,memory.total --format=csv,noheader || die "GPU $GPU_ID is unavailable."
  local vram_mb
  vram_mb=$(nvidia-smi -i "$GPU_ID" --query-gpu=memory.total --format=csv,noheader,nounits | tr -d ' ')
  export MAX_MODEL_LEN=${MAX_MODEL_LEN:-$(( vram_mb < 60000 ? 8192 : 32768 ))}
  [[ -r /dev/kvm && -w /dev/kvm ]] || die "The SWE-bench microVMs require read/write /dev/kvm."
  [[ -x $PYTHON ]] || die "Missing host Python environment: $PYTHON"
  [[ -s $MODEL_DIR/config.json ]] || die "Missing model: $MODEL_DIR (set MODEL_DIR)."
  [[ -s $IDS && -s $INSTANCES ]] || die "Missing instance IDs or metadata."
  [[ -x ${CLOUD_HYPERVISOR_BIN:-$MT/vm/bin/cloud-hypervisor} ]] || die "Set CLOUD_HYPERVISOR_BIN to an x86_64 Cloud Hypervisor binary."
  [[ -s ${MICROVM_KERNEL:-$MT/vm/kernel/bzImage} ]] || die "Set MICROVM_KERNEL to an x86_64 guest bzImage."
  export CLOUD_HYPERVISOR_BIN=${CLOUD_HYPERVISOR_BIN:-$MT/vm/bin/cloud-hypervisor}
  export MICROVM_KERNEL=${MICROVM_KERNEL:-$MT/vm/kernel/bzImage}
  [[ -d /sys/devices/system/node/node${VM_MEM_NODE} ]] || die "NUMA node $VM_MEM_NODE is unavailable."
  local id
  while IFS= read -r id || [[ -n $id ]]; do
    [[ -z $id ]] && continue
    [[ -s $IMAGES_DIR/$id.ext4 ]] || die "Missing x86_64 guest image: $IMAGES_DIR/$id.ext4"
    if [[ ${TRUST_EXISTING_IMAGES:-0} != 1 ]]; then
      [[ -s $IMAGES_DIR/$id.ext4.arch ]] || die "Guest image $id has no architecture marker; rebuild it with a100/build_images.sh or set TRUST_EXISTING_IMAGES=1 for verified x86_64 images."
      [[ $(cat "$IMAGES_DIR/$id.ext4.arch") == x86_64 ]] || die "Guest image $id is not marked x86_64."
    fi
  done < "$IDS"
  export MAX_OUTPUT_TOKENS=${MAX_OUTPUT_TOKENS:-$(( MAX_MODEL_LEN < 16384 ? 4096 : 16384 ))}
  (( MAX_OUTPUT_TOKENS < MAX_MODEL_LEN )) || die "MAX_OUTPUT_TOKENS must be below MAX_MODEL_LEN."
}

new_run() {
  RUN=${RUN:-$MT/runs/a100-${1}-$(date -u +%Y%m%d-%H%M%S)-$$}
  [[ ! -e $RUN ]] || die "Output already exists: $RUN"
  mkdir -p "$RUN"
  RUN=$(realpath "$RUN")
  export RUN
  "$PYTHON" configs/make_mini_config.py "$VLLM_PORT" "$RUN/agent.yaml"
  nvidia-smi -i "$GPU_ID" > "$RUN/gpu.txt"
  echo "Run: $RUN"
}

stop_server() {
  if [[ -n $container_name ]]; then
    docker stop -t 10 "$container_name" >/dev/null 2>&1 || true
  fi
  if [[ -n $server_pid ]]; then
    wait "$server_pid" 2>/dev/null || true
  fi
}
trap stop_server EXIT INT TERM

start_server() {
  local out=$1
  mkdir -p "$out" "$RUN/cache"
  echo "${KV_DTYPE:-auto}" > "$RUN/kv_dtype.txt"
  curl --max-time 2 -fsS "$VLLM_URL/health" >/dev/null 2>&1 && die "Port $VLLM_PORT already serves a model."
  local vram_mb offload
  vram_mb=$(nvidia-smi -i "$GPU_ID" --query-gpu=memory.total --format=csv,noheader,nounits | tr -d ' ')
  # The BF16 27B checkpoint is about 54 GB. A 40 GB A100 needs weight offload.
  offload=${CPU_OFFLOAD_GB:-$(( vram_mb < 60000 ? 24 : 0 ))}
  container_name="vista-a100-$USER-$$"
  local args=(serve /model --served-model-name qwen3.8-27b --host 127.0.0.1
    --port "$VLLM_PORT" --dtype bfloat16 --kv-cache-dtype "${KV_DTYPE:-auto}"
    --max-model-len "${MAX_MODEL_LEN:-8192}" --max-num-seqs "${MAX_NUM_SEQS:-8}"
    --gpu-memory-utilization "${GPU_UTIL:-0.90}" --cpu-offload-gb "$offload"
    --enable-prefix-caching --reasoning-parser qwen3
    --enable-auto-tool-choice --tool-call-parser qwen3_xml
    --limit-mm-per-prompt '{"image":0,"video":0}')
  if [[ -n ${KV_CACHE_BYTES:-} ]]; then args+=(--kv-cache-memory-bytes "$KV_CACHE_BYTES"); fi
  printf '%q ' docker run --rm --name "$container_name" --gpus "device=$GPU_ID" --network host --ipc host --entrypoint vllm \
    --mount "type=bind,src=$MODEL_DIR,dst=/model,readonly" \
    --mount "type=bind,src=$RUN/cache,dst=/cache" \
    -e HF_HUB_OFFLINE=1 -e HOME=/cache -e VLLM_CACHE_ROOT=/cache/vllm \
    -e XDG_CACHE_HOME=/cache -e TRITON_CACHE_DIR=/cache/triton \
    "$IMAGE" "${args[@]}" > "$out/vllm.command"
  echo >> "$out/vllm.command"
  docker run --rm --name "$container_name" --gpus "device=$GPU_ID" --network host --ipc host --entrypoint vllm \
    --mount "type=bind,src=$MODEL_DIR,dst=/model,readonly" \
    --mount "type=bind,src=$RUN/cache,dst=/cache" \
    -e HF_HUB_OFFLINE=1 -e HOME=/cache -e VLLM_CACHE_ROOT=/cache/vllm \
    -e XDG_CACHE_HOME=/cache -e TRITON_CACHE_DIR=/cache/triton \
    "$IMAGE" "${args[@]}" > "$out/vllm.log" 2>&1 &
  server_pid=$!
  local deadline=$((SECONDS + ${HEALTH_TIMEOUT_S:-1800}))
  until curl --max-time 2 -fsS "$VLLM_URL/health" >/dev/null 2>&1; do
    if ! kill -0 "$server_pid" 2>/dev/null || (( SECONDS >= deadline )); then
      tail -80 "$out/vllm.log" >&2 || true
      die "vLLM failed to become healthy."
    fi
    sleep 3
  done
  echo "vLLM ready (GPU $GPU_ID, CPU offload ${offload} GiB)."
}

run_driver() {
  local n=$1 jobs=$2 out=$3
  local driver_args=()
  [[ -z ${VM_CPUSET:-} ]] || driver_args=(--vm-cpuset "$VM_CPUSET")
  "$PYTHON" sdebench_mt/driver.py --tenants "$n" --jobs "$jobs" --out "$out" \
    --ids "$IDS" --instances "$INSTANCES" --images "$IMAGES_DIR" \
    --agent-config "$RUN/agent.yaml" --vm-mem-node "$VM_MEM_NODE" \
    --vm-mem-mb "${VM_MEM_MB:-4096}" --min-mem-frac "${MIN_MEM_FRAC:-0.10}" \
    "${driver_args[@]}"
}
