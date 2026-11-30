#!/usr/bin/env bash
# SWE-bench Verified: 25 random instances (mini-swe-agent --shuffle, fixed seed 42), 1 worker,
# chatgpt/gpt-5.6-luna via LiteLLM ChatGPT OAuth (overlay swebench_chatgpt.yaml), reasoning_effort=high (pinned), traces on.
set -uo pipefail
R=/home/cc/runs/swebench25-gpt56luna-high
cd "$R"
source /home/cc/mini-swe-agent/.venv/bin/activate
date -u +%FT%TZ > "$R/run_started_at"
mini-extra swebench --subset verified --split test --shuffle --slice 0:25 -w 1 \
  -c swebench.yaml -c swebench_chatgpt.yaml -c model.model_kwargs.reasoning_effort=high -o "$R"
code=$?
date -u +%FT%TZ > "$R/run_finished_at"
echo "$code" > "$R/run_exit_code"
exit "$code"
