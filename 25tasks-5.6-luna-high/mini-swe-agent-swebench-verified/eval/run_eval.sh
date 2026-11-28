#!/usr/bin/env bash
# Official SWE-bench harness (~/SWE-bench, tag v5.0.1) on the 25 predictions of the high-effort run.
# 1) model predictions, 2) gold (reference) patches on the same 25 instances as a sanity check of the environment.
# Uses the local swebench/sweb.eval.x86_64.* images the agent ran in (same names as the dataset's `image` field).
set -uo pipefail
E=/home/cc/runs/swebench25-gpt56luna-high/eval
cd "$E"
export PATH=/home/cc/SWE-bench/.venv/bin:$PATH
IDS=$(python -c "import json; print(' '.join('-i ' + k for k in json.load(open('../preds.json'))))")
date -u +%FT%TZ > started_at
swebench eval verified -p ../preds.json --run-id gpt56luna-high -j 8 --report-dir reports 2>&1 | tee eval_preds.log
echo "${PIPESTATUS[0]}" > preds_exit_code
swebench eval verified --gold $IDS --run-id gold-check -j 8 --report-dir reports 2>&1 | tee eval_gold.log
echo "${PIPESTATUS[0]}" > gold_exit_code
date -u +%FT%TZ > finished_at
