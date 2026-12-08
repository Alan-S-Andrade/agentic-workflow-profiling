# Sourced by vista/*.sh. GB10 emulation on a Vista GH200 node: everything (weights via UVA, KV via
# memtier_kvpool HOST_NUMA, vLLM host memory, microVMs, page cache) lives on NUMA node 0 (Grace
# LPDDR5X, ~118 GiB, close to GB10's 116 GiB); HBM keeps only context, activations and graphs.
VISTA_QWEN_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# Keep this checkout self-contained for code/configs while allowing the large runtime
# assets (model weights and vLLM image) to remain on shared WORK storage.
export MT=${MT:-$VISTA_QWEN_DIR}
export SHARED=${SHARED:-$VISTA_QWEN_DIR}
[[ -e $HOME/GH04 ]] && source $HOME/sdebench-mt/vista/gh04/env_gh04.sh
module load tacc-apptainer >/dev/null 2>&1
export SIF=$SHARED/containers/vllm-openai-v0.30.0.sif
# GB10 had 18 online cores: vLLM 4, sandboxes 14.
export VLLM_CPUS=${VLLM_CPUS:-0-3} VM_CPUSET=${VM_CPUSET:-4-17}
export QUANT=fp8 MODEL=${MODEL:-Qwen3.8-27B-FP8}
# All weights in Grace memory: more than the FP8 checkpoint's size, so every offloadable layer moves.
export CPU_OFFLOAD_GIB=${CPU_OFFLOAD_GIB:-40}
export KV_GIB=${KV_GIB:-24} KV_MAX_GIB=${KV_MAX_GIB:-} HOG_GIB=${HOG_GIB:-0} HOG_FREE_GIB=${HOG_FREE_GIB:-}
export BROKER_ARGS=${BROKER_ARGS:-"--low 13 --high 17 --step 2 --metric all"} FREE_METRIC=${FREE_METRIC:-all}
export MIN_MEM_FRAC=${MIN_MEM_FRAC:-0.10}
export IMAGES_DIR=/tmp/$USER-images
# LLM client: 20 min per call (5 min killed normal reasoning calls in smoke 1158407; pending owner decision), one retry in total (litellm num_retries=0 in make_mini_config.py)
export LLM_TIMEOUT_S=${LLM_TIMEOUT_S:-1200} MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT=${MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT:-2}
