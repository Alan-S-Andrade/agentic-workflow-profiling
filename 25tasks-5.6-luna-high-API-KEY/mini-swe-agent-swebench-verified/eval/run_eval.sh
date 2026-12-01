#!/usr/bin/env bash
# Official SWE-bench harness (v5.0.1) on a run's preds.json, then on the gold patches of the same instances as a check
# of the environment. Uses the local swebench/sweb.eval.x86_64.* images the agent ran in.
#   ./eval.sh RUN_DIR [WORKERS]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; SRC="$(dirname "$HERE")/src"
R="$(realpath "${1:?Usage: eval.sh RUN_DIR [WORKERS]}")"; J="${2:-8}"
[[ -f "$R/preds.json" ]] || { echo "No preds.json in $R" >&2; exit 1; }
[[ -x "$SRC/venv-swebench-eval/bin/swebench" ]] || { echo "Run ../setup.sh eval first." >&2; exit 1; }
E="$R/eval"; mkdir -p "$E/provenance" && cp "$HERE/eval.sh" "$E/run_eval.sh" && cd "$E" || exit 1
export PATH="$SRC/venv-swebench-eval/bin:$PATH" HF_HOME="$SRC/hf-cache"
git -C "$SRC/SWE-bench" rev-parse HEAD > provenance/swebench_git_head
git -C "$SRC/SWE-bench" status --porcelain > provenance/swebench_git_status
git -C "$SRC/SWE-bench" describe --tags > provenance/swebench_tag
VIRTUAL_ENV="$SRC/venv-swebench-eval" PATH="$HOME/.local/bin:$PATH" uv pip freeze > provenance/pip_freeze.txt 2>/dev/null
sha256sum ../preds.json > provenance/preds.sha256
IDS=$(python -c "import json; print(' '.join('-i ' + k for k in json.load(open('../preds.json'))))")
date -u +%FT%TZ > started_at
swebench eval verified -p ../preds.json --run-id gpt56luna-high -j "$J" --report-dir reports 2>&1 | tee eval_preds.log
echo "${PIPESTATUS[0]}" > preds_exit_code
swebench eval verified --gold $IDS --run-id gold-check -j "$J" --report-dir reports 2>&1 | tee eval_gold.log
echo "${PIPESTATUS[0]}" > gold_exit_code
date -u +%FT%TZ > finished_at
