#!/usr/bin/env bash
# Local equivalent of slurm/serve_smoke.slurm.
source "$(dirname "$0")/common.sh"
check_host
new_run smoke
start_server "$RUN"
curl -fsS "$VLLM_URL/v1/chat/completions" -H 'Content-Type: application/json' \
  -d '{"model":"qwen3.8-27b","max_tokens":256,"messages":[{"role":"user","content":"Say hello."}]}' \
  > "$RUN/chat.json"
"$PYTHON" - "$RUN/chat.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r['choices'][0]['message']['content']
print('Chat response OK')
PY
run_driver 1 1 "$RUN/N1"
run_driver 4 4 "$RUN/N4"
"$PYTHON" sdebench_mt/analyze.py "$RUN"
