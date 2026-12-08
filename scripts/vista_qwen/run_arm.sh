#!/usr/bin/env bash
# One GB10-emulation cell with a fresh vLLM server on a Vista GH200 node.
# Usage: run_arm.sh <static|elastic> <N> [jobs (default 2N)]
#   static : memtier_kvpool fixed at KV_GIB (node 0), no broker
#   elastic: memtier_kvpool from KV_GIB up to KV_MAX_GIB, gb10/kv_broker.py resizes it
# Output: runs/emu-<arm>-<TAG>_<SWEEP_ID>/N<n>/ (same layout as the GB10 runs).
set -o pipefail
source "$(dirname "$0")/env.sh"
cd $MT
if [[ -x $MT/env/venv/bin/python ]]; then
  PYTHON=$MT/env/venv/bin/python
elif [[ -x $SHARED/env/venv/bin/python ]]; then
  PYTHON=$SHARED/env/venv/bin/python
else
  echo "Python environment not found: expected $MT/env/venv or $SHARED/env/venv" >&2
  exit 1
fi
ARM=${1:?usage: run_arm.sh <static|elastic> <N> [jobs]} N=${2:?N} JOBS=${3:-$(( 2 * $2 ))}
export SWEEP_ID=${SWEEP_ID:-$(date +%Y%m%d-%H%M)}
RUN=$MT/runs/emu-${ARM}${TAG:+-$TAG}_$SWEEP_ID
export VLLM_OUT=$RUN/N$N
[[ -s $VLLM_OUT/summary.json ]] && { echo "$ARM N=$N already complete, skipping"; exit 0; }
mkdir -p $VLLM_OUT
CAP=${KV_MAX_GIB:-$KV_GIB}; [[ $ARM == static ]] && CAP=$KV_GIB
cat > $VLLM_OUT/arm.json <<J
{"arm": "$ARM", "tag": "${TAG:-}", "tenants": $N, "jobs": $JOBS, "quant": "$QUANT", "kv_gib": $KV_GIB, "kv_max_gib": $CAP,
 "kv_location": "host_numa node 0", "cpu_offload_gib": $CPU_OFFLOAD_GIB, "hog_gib": $HOG_GIB, "hog_free_gib": "${HOG_FREE_GIB:-}",
 "free_metric": "$FREE_METRIC", "broker_args": "$([[ $ARM == elastic ]] && echo $BROKER_ARGS)", "min_mem_frac": $MIN_MEM_FRAC,
 "vllm_cpus": "$VLLM_CPUS", "vm_cpuset": "$VM_CPUSET", "sandbox": "microvm", "host": "$(hostname)", "site": "Vista GH200 (GB10 emulation)",
 "budget_gib": "${BUDGET_GIB:-}", "hog_after_server": "${HOG_AFTER_SERVER:-0}", "mem_profile": "${MEM_PROFILE:-}", "vm_mem_mb": ${VM_MEM_MB:-4096}, "balloon": "${MICROVM_BALLOON:-0}",
 "swap_gb": "${MICROVM_SWAP_GB:-0}", "tiering": "${TIERING:-none}", "admission": "${ADMISSION:-frac}", "spikes": "${SPIKES:-}",
 "broker": "${BROKER:-gb10/kv_broker.py}", "llm_timeout_s": ${LLM_TIMEOUT_S:-300}, "llm_attempts": ${MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT:-10},
 "seed": "${MEM_PROFILE_SEED:-}", "run_minutes": "${RUN_MINUTES:-}", "lmcache": "${LMCACHE:-0}", "lmcache_disk_gb": ${LMC_DISK_GB:-200}, "lmcache_l1_gb": ${LMC_L1_GB:-8}, "slurm_job": "${SLURM_JOB_ID:-}", "driver": "$(nvidia-smi --query-gpu=driver_version --format=csv,noheader)", "started": "$(date -Is)"}
J
node0_free_gib() {  # FREE_METRIC as in kv_broker.py --metric
  if [[ $FREE_METRIC == all ]]; then
    awk '/MemFree|FilePages/{s+=$4} /Shmem:/{s-=$4} END{print int(s/1048576)}' /sys/devices/system/node/node0/meminfo
  else
    awk '/MemFree|Inactive\(file\)/{s+=$4} END{print int(s/1048576)}' /sys/devices/system/node/node0/meminfo
  fi
}
mem_report() { echo "$1: node0 free $(node0_free_gib) GiB; FilePages node0/node1 MB $(numastat -m | awk '/^FilePages/{print $2"/"$3}'); HBM used $(nvidia-smi --query-gpu=memory.used --format=csv,noheader)"; }
stop_all() {
  [[ -n $BROKER_PID ]] && kill $BROKER_PID 2>/dev/null; [[ -n $VLLM_PID ]] && kill $VLLM_PID 2>/dev/null
  [[ -n $LMC_PID ]] && kill $LMC_PID 2>/dev/null; [[ -n $LMC_CLEAN_PID ]] && kill $LMC_CLEAN_PID 2>/dev/null
  [[ -n $MEMOWN_PID ]] && kill $MEMOWN_PID 2>/dev/null; [[ -n $SPIKES_PID ]] && kill $SPIKES_PID 2>/dev/null
  # the driver and its tenant processes outlive a SIGTERM to this script (gh04 2026-12-02: a stopped run's tenants
  # kept working against the next run's server)
  pkill -u $USER -f "[s]debench_mt/driver.py --tenants|[s]debench_mt/driver.py -n"; pkill -u $USER -f "[m]ultiprocessing.spawn"
  sleep 5; pkill -u $USER -f "vllm serve" 2>/dev/null; pkill -u $USER cloud-hypervisor 2>/dev/null
  for p in $HOG_PIDS; do kill $p 2>/dev/null; done
}
trap stop_all EXIT
start_hog() {  # hold $1 GiB of node 0 until the run ends
  [[ -x vista/hog ]] || gcc -O2 -o vista/hog vista/hog.c
  numactl --membind=0 vista/hog $1 > $VLLM_OUT/hog.log 2>&1 & HOG_PIDS="$HOG_PIDS $!"
  until grep -q holding $VLLM_OUT/hog.log; do kill -0 $! 2>/dev/null || { cat $VLLM_OUT/hog.log; exit 1; }; sleep 2; done
  # the budget must be firm: the kernel OOM killer must never pick the hog (gh04 2026-12-02: it did, and the run
  # silently lost its budget). With root, exempt it; then an OOM falls on vLLM or a VM, a real failure.
  sudo -n sh -c "echo -1000 > /proc/$!/oom_score_adj" 2>/dev/null && echo "hog oom_score_adj -1000"
  cat $VLLM_OUT/hog.log
  echo $(( $(cat $VLLM_OUT/hog_gib 2>/dev/null || echo 0) + $1 )) > $VLLM_OUT/hog_gib
}
node0_total_gib() { awk '/MemTotal/{print int($4/1048576)}' /sys/devices/system/node/node0/meminfo; }

{ echo "== preamble"; hostname; date -Is; numactl -H | head -4; numastat -m | grep -E "^(MemTotal|MemFree|MemUsed|FilePages|Shmem|AnonPages)"
  nvidia-smi --query-gpu=name,memory.used,memory.total,driver_version --format=csv; } | tee $VLLM_OUT/preamble.txt

echo "== staging images to $IMAGES_DIR"; mkdir -p $IMAGES_DIR
for i in $(cat configs/instances_ok.txt); do
  [[ -s $IMAGES_DIR/$i.ext4 ]] || numactl --membind=0 cp --sparse=always vm/images/$i.ext4 $IMAGES_DIR/ &
done; wait
$PYTHON configs/make_mini_config.py ${VLLM_PORT:-8000}
rm -rf /tmp/$USER-vms
# Page cache on node 1 (HBM) would count as GPU memory; evict our files and flush node 1.
mem_report "before evict"
python3 slurm/evict_pagecache.py $IMAGES_DIR ${MODEL_DIR:-$SHARED/models}/$MODEL
numactl --membind=1 python3 slurm/flush_hbm_pagecache.py 1 2>/dev/null
mem_report "after evict"
(( HOG_GIB > 0 )) && start_hog $HOG_GIB
if [[ -n $BUDGET_GIB && ${HOG_AFTER_SERVER:-0} != 1 ]]; then  # firm budget: everything (OS, vLLM, KV, VMs, page cache) shares BUDGET_GIB of node 0
  start_hog $(( $(node0_total_gib) - BUDGET_GIB - HOG_GIB ))
  mem_report "after budget hog"
fi

echo "== starting vLLM"; date
mkdir -p /tmp/$USER-vllm-cache
PORT=${VLLM_PORT:-8000}
# SSD tier (LMCACHE=1): LMCache multiprocess server (the only LMCache connector that serves this
# hybrid model) with a node-0 staging buffer (L1, 8 GB: one 1568-token chunk of this model is 205 MB and a
# request stores or prefetches all its chunks through L1 at once) and an O_DIRECT store on the node NVMe (L2).
# skip_l1: L1 is only a write/prefetch buffer (keys leave it once on disk), so DRAM is not a cache tier.
LMC_ARGS=() LMC_ENV=""
if [[ ${LMCACHE:-0} == 1 ]]; then
  # lmcache_driven: the server maps the KV pool itself (VMM IPC), which needs every KV tensor inside one
  # fd-exportable physical allocation: one chunk = the whole (static) pool.
  LMC_SOCK=/tmp/$USER-lmc-fd.sock
  LMC_ENV=",MEMTIER_KVPOOL_EXPORT_FD=1,MEMTIER_KVPOOL_CHUNK_MB=$(( CAP * 1024 )),MEMTIER_LMC_FD_SOCK=$LMC_SOCK"
  rm -rf /tmp/$USER-lmcache; mkdir -p /tmp/$USER-lmcache
  taskset -c $VLLM_CPUS numactl --membind=0 apptainer exec --nv --cleanenv --bind /tmp/$USER-lmcache:/tmp/$USER-lmcache \
    --bind $MT/vista:/opt/memtier-vista --env MEMTIER_LMC_FD_SOCK=$LMC_SOCK $SIF \
    python3 /opt/memtier-vista/lmc_server.py --host localhost --port ${LMC_PORT:-15555} \
      --chunk-size ${LMC_CHUNK:-1568} \
      --l1-size-gb ${LMC_L1_GB:-8} --l1-init-size-gb ${LMC_L1_GB:-8} --eviction-policy LRU --l2-store-policy skip_l1 --prometheus-port ${LMC_PROM_PORT:-19090} \
      --l2-adapter "{\"type\":\"fs\",\"base_path\":\"/tmp/$USER-lmcache\",\"use_odirect\":true}" \
      > $VLLM_OUT/lmcache_server.log 2>&1 & LMC_PID=$!
  for i in $(seq 1 60); do grep -q "cache server is running" $VLLM_OUT/lmcache_server.log && break
    kill -0 $LMC_PID 2>/dev/null || { echo "LMCache server died"; tail -30 $VLLM_OUT/lmcache_server.log; exit 1; }; sleep 2; done
  echo "LMCache server up (pid $LMC_PID)"
  # LMCache's fs store has no capacity limit and this model writes ~131 KB/token (mostly GDN state
  # snapshots), so cap the tier at LMC_DISK_GB by deleting the oldest files (FIFO); lookups check the
  # file on disk, so a deleted chunk is a miss.
  ( cap=$(( ${LMC_DISK_GB:-200} * 1024 )); while sleep 20; do
      used=$(du -sm /tmp/$USER-lmcache | cut -f1)
      (( used > cap )) || continue
      find /tmp/$USER-lmcache -type f -printf '%T@ %s %p\n' | sort -n | awk -v over=$(( (used - cap * 9 / 10) * 1048576 )) '{ if (s >= over) exit; s += $2; print $3 }' | xargs -r rm -f
      echo "$(date +%s) evicted to $(du -sm /tmp/$USER-lmcache | cut -f1) MB" >> $VLLM_OUT/lmcache_disk_evict.log
    done ) & LMC_CLEAN_PID=$!
  LMC_ARGS=(--kv-transfer-config "{\"kv_connector\":\"LMCacheMPConnector\",\"kv_connector_module_path\":\"lmcache.integration.vllm.lmcache_mp_connector\",\"kv_role\":\"kv_both\",\"kv_connector_extra_config\":{\"lmcache.mp.port\":${LMC_PORT:-15555},\"lmcache.mp.mp_transfer_mode\":\"lmcache_driven\",\"lmcache.mp.use_vmm_api\":true}}")
fi
if [[ -n ${VLLM_VENV:-} ]]; then  # gh04 (Chameleon): pip venv instead of the Apptainer image
  env HF_HUB_OFFLINE=1 VLLM_CACHE_ROOT=$HOME/.cache/vllm CUDA_HOME=${CUDA_HOME_VENV:-$HOME/cuda13_home} \
    PATH=${CUDA_HOME_VENV:-$HOME/cuda13_home}/bin:$VLLM_VENV/bin:$PATH \
    PYTHONPATH=$MT/e3_vllm_patch VLLM_PLUGINS=memtier_kvpool MEMTIER_KVPOOL_NUMA_NODE=0 MEMTIER_KVPOOL_INIT_GIB=$KV_GIB \
    MEMTIER_KVPOOL_GROW_SLACK_GIB=${GROW_SLACK_GIB:-2} MEMTIER_KVPOOL_WARMUP_FULL=${KVPOOL_WARMUP_FULL:-1} MEMTIER_MLOCK=${MEMTIER_MLOCK:-1} \
  taskset -c $VLLM_CPUS numactl --membind=0 $VLLM_VENV/bin/vllm serve $MODEL_DIR/$MODEL \
    --served-model-name qwen3.8-27b --host 127.0.0.1 --port $PORT \
    --max-model-len ${MAX_MODEL_LEN:-131072} --kv-cache-dtype fp8 --gpu-memory-utilization ${GPU_UTIL:-0.6} \
    --enable-prefix-caching --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_xml \
    --limit-mm-per-prompt '{"image":0,"video":0}' --max-num-seqs ${MAX_NUM_SEQS:-64} --enable-prompt-tokens-details \
    --cpu-offload-gb $CPU_OFFLOAD_GIB --kv-cache-memory-bytes $(( CAP * 1073741824 )) ${MORE_VLLM_ARGS:-} > $VLLM_OUT/vllm.log 2>&1 &
else
taskset -c $VLLM_CPUS numactl --membind=0 apptainer exec --nv --cleanenv \
  --bind $SHARED/models:/models --bind /tmp/$USER-vllm-cache:/cache --bind $MT/e3_vllm_patch:/opt/memtier_kvpool --bind $MT/vista:/opt/memtier-vista \
  --env HF_HUB_OFFLINE=1,HOME=/cache,VLLM_CACHE_ROOT=/cache/vllm,XDG_CACHE_HOME=/cache,TRITON_CACHE_DIR=/cache/triton,TORCHINDUCTOR_CACHE_DIR=/cache/inductor \
  --env PYTHONPATH=/opt/memtier_kvpool,VLLM_PLUGINS=memtier_kvpool,MEMTIER_KVPOOL_NUMA_NODE=0,MEMTIER_KVPOOL_INIT_GIB=$KV_GIB,MEMTIER_KVPOOL_GROW_SLACK_GIB=${GROW_SLACK_GIB:-2},MEMTIER_KVPOOL_WARMUP_FULL=${KVPOOL_WARMUP_FULL:-1},MEMTIER_MLOCK=${MEMTIER_MLOCK:-1}$LMC_ENV \
  $SIF vllm serve /models/$MODEL \
    --served-model-name qwen3.8-27b --host 127.0.0.1 --port $PORT \
    --max-model-len ${MAX_MODEL_LEN:-131072} --kv-cache-dtype fp8 --gpu-memory-utilization ${GPU_UTIL:-0.6} \
    --enable-prefix-caching --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_xml \
    --limit-mm-per-prompt '{"image":0,"video":0}' --max-num-seqs ${MAX_NUM_SEQS:-64} --enable-prompt-tokens-details \
    --cpu-offload-gb $CPU_OFFLOAD_GIB --kv-cache-memory-bytes $(( CAP * 1073741824 )) "${LMC_ARGS[@]}" ${MORE_VLLM_ARGS:-} > $VLLM_OUT/vllm.log 2>&1 &
fi
VLLM_PID=$!; echo $VLLM_PID > $VLLM_OUT/vllm.pid
for i in $(seq 1 360); do
  curl -sf http://127.0.0.1:$PORT/health >/dev/null && { echo "vLLM healthy after $((i*5))s"; break; }
  kill -0 $VLLM_PID 2>/dev/null || { echo "vLLM died"; tail -50 $VLLM_OUT/vllm.log; exit 1; }
  sleep 5
done
curl -sf http://127.0.0.1:$PORT/health >/dev/null || { echo "vLLM not healthy"; tail -50 $VLLM_OUT/vllm.log; exit 1; }
export VLLM_URL=http://127.0.0.1:$PORT
grep -iE "KV cache|maximum concurrency|model weights|offload|kvpool" $VLLM_OUT/vllm.log | tail -8
curl -s $VLLM_URL/kv_pool; echo
mem_report "server up"
# Where the server's memory sits: node 0 = Grace LPDDR5X, node 1 = HBM (host-mapped pages only).
{ numastat -p $(pgrep -u $USER -f "vllm serve" | tr '\n' ' ') 2>/dev/null; nvidia-smi; } > $VLLM_OUT/placement.txt
if [[ -n $BUDGET_GIB && ${HOG_AFTER_SERVER:-0} == 1 ]]; then
  # same fixed size, allocated once the server is up: forces the kernel to reclaim the KV pages vLLM's startup
  # warmup left in the NVIDIA driver pool before any sandbox exists (2026-11-25 swap fix, option A)
  start_hog $(( $(node0_total_gib) - BUDGET_GIB - HOG_GIB ))
  mem_report "after budget hog (post-start)"
fi
if [[ -n $HOG_FREE_GIB ]]; then  # same budget for sandboxes + KV growth as the GB10 E3 runs
  f=$(node0_free_gib); echo "node0 free before hog: $f GiB"
  (( f > HOG_FREE_GIB )) && start_hog $(( f - HOG_FREE_GIB ))
  echo "node0 free after hog: $(node0_free_gib) GiB"
fi
if [[ -f vista/microbench.py ]]; then
  echo "== microbenchmark"; python3 vista/microbench.py --url $VLLM_URL --out $VLLM_OUT/microbench.json 2>&1 | tee -a $VLLM_OUT/preamble.txt
else
  echo "Skipping optional Vista microbenchmark (vista/microbench.py not staged)"
fi
{ mem_report "after microbench"; numastat -m | grep -E "^(MemFree|MemUsed|FilePages|Shmem|AnonPages)"; } | tee -a $VLLM_OUT/preamble.txt
if [[ ${PROTECT_VLLM:-0} == 1 ]]; then
  # C3b on gh04: with memory binding, the kernel OOM killer picked vLLM (largest process) and every task died with it.
  # Exempt vLLM so an overflow kills a sandbox VM instead: a sandbox-caused failure the C3 metric counts.
  for p in $(pgrep -u $USER -f "[v]llm serve|[V]LLM::EngineCor"); do sudo -n sh -c "echo -1000 > /proc/$p/oom_score_adj"; done
  echo "vLLM oom_score_adj -1000 ($(pgrep -u $USER -f '[v]llm serve|[V]LLM::EngineCor' | wc -l) processes)"
fi
if [[ ${DROP_CACHES_AFTER_START:-0} == 1 ]]; then
  # gh04: the weights' page cache from the model load stays Active(file); the frac admission rule counts only
  # MemFree + Inactive(file), so it never admitted a VM (C1 D 2026-12-02 deadlocked for 2 h). Drop it, as Vista's
  # pre-start evict left no such cache.
  sync; sudo -n sh -c "echo 3 > /proc/sys/vm/drop_caches"; mem_report "after drop_caches"
fi
if [[ -f sdebench_mt/memown.py ]]; then
  python3 sdebench_mt/memown.py --out $VLLM_OUT/memown.jsonl --vllm-pid $VLLM_PID --url $VLLM_URL --hog-file $VLLM_OUT/hog_gib & MEMOWN_PID=$!
fi
if [[ $ARM == elastic ]]; then
  python3 ${BROKER:-gb10/kv_broker.py} --url $VLLM_URL --log $VLLM_OUT/broker.jsonl $BROKER_ARGS > $VLLM_OUT/broker.out 2>&1 & BROKER_PID=$!
fi
[[ -n $SPIKES ]] && { python3 vista/spikes_vm.py $SPIKES --log $VLLM_OUT/spikes.jsonl & SPIKES_PID=$!; }
[[ ${SMOKE:-0} == lmcache ]] && { bash vista/smoke_lmcache.sh 2>&1 | tee $VLLM_OUT/smoke.txt; exit 0; }
[[ ${SMOKE:-0} == 1 ]] && { bash vista/smoke_checks.sh 2>&1 | tee $VLLM_OUT/smoke.txt; exit 0; }
( while kill -0 $VLLM_PID 2>/dev/null; do echo "$(date +%s) $(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits) $(du -sm /tmp/$USER-lmcache 2>/dev/null | cut -f1)"; sleep 30; done ) > $VLLM_OUT/hbm_used.txt &
echo "== $ARM N=$N jobs=$JOBS"; date
[[ -n $RUN_MINUTES ]] && DRIVER_ARGS="$DRIVER_ARGS --hard-stop $(( $(date +%s) + RUN_MINUTES * 60 )) --dispatch-deadline $(( $(date +%s) + RUN_MINUTES * 60 ))"
$PYTHON sdebench_mt/driver.py -n $N --jobs $JOBS --out $VLLM_OUT --vm-cpuset "$VM_CPUSET" --min-mem-frac $MIN_MEM_FRAC --vm-mem-mb ${VM_MEM_MB:-4096} ${DRIVER_ARGS:-}
[[ ${SKIP_POST:-0} == 1 ]] && {
  [[ -f sdebench_mt/metrics_mt.py ]] && $PYTHON sdebench_mt/metrics_mt.py $VLLM_OUT | tail -1
  exit 0
}
$PYTHON chameleon/prefill_cost.py --url $VLLM_URL --out $VLLM_OUT/prefill_cost.json \
  || echo "prefill calibration failed (non-fatal)"
$PYTHON sdebench_mt/analyze.py $RUN | tail -3
$PYTHON chameleon/recompute.py $RUN | tail -4
$PYTHON chameleon/timeline.py $RUN | tail -3
if [[ -f sdebench_mt/metrics_mt.py ]]; then
  $PYTHON sdebench_mt/metrics_mt.py $VLLM_OUT | tail -1
else
  echo "Skipping optional metrics_mt.py; analyze.py reports resolved count/rate."
fi
