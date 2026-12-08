#!/usr/bin/env bash
# One-time setup per lease (idempotent): Apptainer, Python env, pinned Qwen FP8 weights,
# SWEBench-verified-mini catalog, Cloud Hypervisor, and guest kernel. Instance images and the
# vLLM SIF are built by `chameleon/build_images.sh`.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd $MT

echo "== apptainer"
bash chameleon/install_apptainer.sh

echo "== python env (ghconfig.md §3, §9.1)"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/0.12.22/install.sh | sh
[[ -x env/venv/bin/python ]] || uv venv -q -p 3.12.15 env/venv
VIRTUAL_ENV=env/venv uv pip install -q mini-swe-agent==2.4.6 swebench==5.0.2 litellm==1.103.2 \
  datasets==5.0.1 "huggingface_hub[cli]==1.33.0" httpx==0.28.1 matplotlib==3.11.2 \
  openai==2.54.0 pyyaml==6.0.3 numpy==2.5.3 pandas aiohttp
env/venv/bin/python --version

echo "== Cloud Hypervisor v53.0 + guest kernel (sha256 from ghconfig.md §3)"
mkdir -p vm/bin vm/kernel vm/images containers runs
R=https://github.com/cloud-hypervisor
[[ -s vm/bin/cloud-hypervisor ]] || curl -fsSL -o vm/bin/cloud-hypervisor $R/cloud-hypervisor/releases/download/v53.0/cloud-hypervisor-static-aarch64
[[ -s vm/bin/ch-remote ]] || curl -fsSL -o vm/bin/ch-remote $R/cloud-hypervisor/releases/download/v53.0/ch-remote-static-aarch64
[[ -s vm/kernel/Image ]] || curl -fsSL -o vm/kernel/Image $R/linux/releases/download/ch-release-v6.16.9-20260508/Image-arm64
chmod +x vm/bin/*
sha256sum -c <<'EOF'
f192b510eea1c710cbc439d716bb0573c223fc463dbe3e6523788a2b7ef62850  vm/bin/cloud-hypervisor
69d1b1235381ec50f1b45cf771a7dff4a9013d452833ab34682d6283e2114010  vm/kernel/Image
EOF

echo "== model (serve_vllm.sh binds \$MT/models:/models)"
MODEL_ID=${MODEL_ID:-Qwen/Qwen3.8-27B-FP8}
MODEL_REVISION=${MODEL_REVISION:-c3a462cc3d38cf351f3b26cbd763469eeb74ef81}
MODEL_DIR=${MODEL_DIR:-$MT/models/Qwen3.8-27B-FP8}
mkdir -p "$(dirname "$MODEL_DIR")"
HF_HOME=$MT/models/hf-cache env/venv/bin/hf download "$MODEL_ID" \
  --revision "$MODEL_REVISION" --local-dir "$MODEL_DIR" --max-workers "${HF_MAX_WORKERS:-4}"
[[ -s $MODEL_DIR/config.json ]] || { echo "Model download incomplete: $MODEL_DIR" >&2; exit 1; }

echo "== SWEBench-verified-mini catalog"
mkdir -p data third_party
MINI_REPO=${MINI_REPO:-MariusHobbhahn/swe-bench-verified-mini}
MINI_REV=$(env/venv/bin/python - "$MINI_REPO" <<'PY'
import sys
from huggingface_hub import HfApi
print(HfApi().dataset_info(sys.argv[1]).sha)
PY
)
HF_HOME=$MT/models/hf-cache env/venv/bin/hf download "$MINI_REPO" --repo-type dataset \
  --revision "$MINI_REV" --local-dir "$MT/data/swe-bench-verified-mini"
printf '{"dataset":"%s","revision":"%s"}\n' "$MINI_REPO" "$MINI_REV" \
  > "$MT/data/swe-bench-verified-mini/manifest.json"
MINI_GIT_URL=https://github.com/mariushobbhahn/SWEBench-verified-mini.git
MINI_GIT_REV=${MINI_GIT_REV:-1ce432065d9ed226017ef1ac88b5f91818383c64}
if [[ ! -d third_party/SWEBench-verified-mini/.git ]]; then
  git clone --no-checkout "$MINI_GIT_URL" third_party/SWEBench-verified-mini
fi
git -C third_party/SWEBench-verified-mini fetch --depth=1 origin "$MINI_GIT_REV"
git -C third_party/SWEBench-verified-mini checkout --detach "$MINI_GIT_REV"

echo "== host checks"
test -r /dev/kvm -a -w /dev/kvm && echo "KVM_RW=yes" || echo "KVM_RW=no (fix /dev/kvm access)"
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
else
  echo "nvidia-smi not available in this shell; run the benchmark job on a GH200 compute node"
fi
