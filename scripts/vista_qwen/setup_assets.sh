#!/usr/bin/env bash
# Fetch pinned GH200 runtime assets and build the validated SWE-bench microVM images.
# Run on a GH200 host with shared storage mounted and network access enabled.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export MT=${MT:-$ROOT} SHARED=${SHARED:-$ROOT}

echo "Asset root: $MT"
if command -v module >/dev/null 2>&1; then
  module load tacc-apptainer/1.4.1 2>/dev/null || module load tacc-apptainer 2>/dev/null || true
fi

bash "$MT/chameleon/setup_node.sh"
command -v apptainer >/dev/null 2>&1 || {
  echo "Apptainer is required to pull the vLLM SIF and build microVM images." >&2
  echo "Load the tacc-apptainer module or install Apptainer 1.4.1, then rerun." >&2
  exit 1
}

echo "== vLLM container and SWE-bench arm64 microVM images"
bash "$MT/chameleon/build_images.sh"

LEGACY_MT_ROOT=${LEGACY_MT_ROOT:-${WORK:-}/memtier-emu}
for asset in vista gb10; do
  if [[ ! -e $MT/$asset && -e $LEGACY_MT_ROOT/$asset ]]; then
    cp -a "$LEGACY_MT_ROOT/$asset" "$MT/$asset"
  fi
done
for asset in memown.py metrics_mt.py; do
  if [[ ! -s $MT/sdebench_mt/$asset && -s $LEGACY_MT_ROOT/sdebench_mt/$asset ]]; then
    cp -a "$LEGACY_MT_ROOT/sdebench_mt/$asset" "$MT/sdebench_mt/$asset"
  fi
done

if [[ ! -d $MT/e3_vllm_patch ]]; then
  plugin_source=${E3_VLLM_PATCH_SOURCE:-$LEGACY_MT_ROOT/e3_vllm_patch}
  if [[ $plugin_source == https://* || $plugin_source == git@* ]]; then
    git clone "$plugin_source" "$MT/e3_vllm_patch"
  elif [[ -d $plugin_source ]]; then
    mkdir -p "$MT/e3_vllm_patch"
    cp -a "$plugin_source"/. "$MT/e3_vllm_patch"/
  else
    echo "No KV pool plugin source found at $plugin_source" >&2
  fi
fi

echo "== asset summary"
du -sh "$MT/models/Qwen3.8-27B-FP8" "$MT/containers" "$MT/vm/bin" "$MT/vm/kernel" "$MT/vm/images" 2>/dev/null || true
if [[ ! -d $MT/e3_vllm_patch ]]; then
  echo "BLOCKER: the custom memtier_kvpool plugin is not in either source repository." >&2
  echo "Set E3_VLLM_PATCH_SOURCE to its checkout/path and rerun, or stage it at $MT/e3_vllm_patch." >&2
  exit 3
fi
echo "Asset bootstrap finished. Review the block above before submitting the vLLM job."
