#!/usr/bin/env bash
# Collect DABstep traces: the official baseline (smolagents 1.3.0 CodeAgent) with chatgpt/gpt-5.6-luna (LiteLLM ChatGPT
# OAuth), reasoning effort high, 1 worker, 250 steps, 16000 output tokens, fixed interpreter, client-side stop: the
# settings of 25tasks-5.6-luna-high (reasons in changes.md).
#   [BACKEND=openai-api] ./run.sh START:STOP [RUN_NAME]      (default: the ChatGPT subscription; see ../README.md)
# START:STOP is a slice of the fixed seed-42 order of the default split (tasks-seed42.txt). 0:25 are the tasks already
# collected, so 25:50 are the next 25. RUN_NAME defaults to dabstep-START-STOP-gpt-5.6-luna-high. The same command
# finishes an interrupted run: tasks already in answers.jsonl are kept, the interrupted one starts over.
# Run it in tmux:  tmux new -s dabstep './run.sh 25:50'    Stop it: tmux kill-session -t dabstep (on Ctrl-C the
# baseline would first finish every task).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; ROOT="$(dirname "$HERE")"; SRC="$ROOT/src"
EFFORT=high SPLIT=default
BACKEND="${BACKEND:-chatgpt}"
case "$BACKEND" in
  chatgpt) MODEL=chatgpt/gpt-5.6-luna SUFFIX=gpt-5.6-luna-high ;;
  openai-api) MODEL=openai/responses/gpt-5.6-luna SUFFIX=gpt-5.6-luna-high-openai-api
    grep -qE '^\s*OPEN(AI)?_API_KEY=' "${OPENAI_API_ENV_FILE:-$HOME/.env}" || { echo "No OPEN_API_KEY in ~/.env." >&2; exit 1; } ;;
  *) echo "BACKEND must be chatgpt or openai-api." >&2; exit 1 ;;
esac
[[ "${1:-}" =~ ^([0-9]+):([0-9]+)$ ]] && (( BASH_REMATCH[1] < BASH_REMATCH[2] )) || { sed -n '2,11s/^# \?//p' "$0" >&2; exit 1; }
FROM=${BASH_REMATCH[1]} TO=${BASH_REMATCH[2]}
NAME="${2:-dabstep-$FROM-$TO-$SUFFIX}"; R="$ROOT/runs/$NAME"; D="$SRC/DABstep"
[[ -x "$SRC/venv-dabstep/bin/python" ]] || { echo "Run ../setup.sh dabstep first." >&2; exit 1; }
[[ "$BACKEND" != chatgpt || -f "${CHATGPT_TOKEN_DIR:-$HOME/.config/litellm/chatgpt}/auth.json" ]] || { echo "No ChatGPT login (see ../README.md)." >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not reachable; try:  sg docker -c \"$0 $*\"" >&2; exit 1; }
exec 9> "$SRC/dabstep.lock"   # released when the run ends, however it ends
flock -n 9 || { echo "Another DABstep collection is running." >&2; exit 1; }
if [[ -f "$R/slice" ]]; then
  [[ "$(cat "$R/slice")" == "$FROM:$TO" ]] || { echo "$R holds slice $(cat "$R/slice"); choose another RUN_NAME." >&2; exit 1; }
  [[ "$(cat "$R/run_exit_code" 2>/dev/null)" != 0 ]] || { echo "$R is already finished." >&2; exit 1; }
  echo "resumed $(date -u +%FT%TZ)" >> "$R/run_resumed"; rm -f "$R/run_exit_code" "$R/run_finished_at"
  cp -n "$R/output/config.yaml" "$R/output/config.first.yaml" 2>/dev/null   # the baseline rewrites it with the tasks left
else
  [[ ! -e "$R" ]] || { echo "$R exists but is not a run directory." >&2; exit 1; }
  mkdir -p "$R/provenance" "$R/output" "$R/phoenix" && echo "$FROM:$TO" > "$R/slice" && echo "$BACKEND" > "$R/backend" && cp "$0" "$R/run.sh"
  sed -n "$((FROM + 1)),${TO}p" "$HERE/tasks-seed42.txt" | paste -sd' ' > "$R/tasks.txt"
  echo "$SPLIT" > "$R/split"; date +%s > "$R/timestamp"; date -u +%FT%TZ > "$R/run_started_at"
fi
TS=$(cat "$R/timestamp")
# The baseline's own check for finished tasks looks for a file it never writes, so finished tasks are left out here.
PENDING=$(python3 - "$R" <<'PY'
import json, sys
from pathlib import Path
r = Path(sys.argv[1]); answers = r / "output/answers.jsonl"
done = {json.loads(line)["task_id"] for line in answers.read_text().splitlines() if line.strip()} if answers.exists() else set()
print(*[t for t in (r / "tasks.txt").read_text().split() if t not in done])
PY
)
[[ -n "$PENDING" ]] || { echo "No tasks left to run in $R." >&2; exit 1; }
source "$SRC/venv-dabstep/bin/activate"
export PYTHONPATH="$D" HF_HOME="$SRC/hf-cache"
[[ "$(cat "$R/backend" 2>/dev/null || echo chatgpt)" == "$BACKEND" ]] || { echo "$R was started with another BACKEND." >&2; exit 1; }

P="$R/provenance"
cp "$HERE/changes.md" "$HERE/misplaced_jumps.patch" "$HERE"/baseline-files/* "$D/baseline/custom_litellm.py" "$P/"
cp "$D/baseline/fixed_interpreter.py" "$P/"     # as run, i.e. with misplaced_jumps.patch
(cd "$D" && git log -1 --format="%H %s" > "$P/dabstep_space_git_head"; git diff > "$P/dabstep_baseline.diff"; git status --porcelain > "$P/dabstep_space_git_status"
 sha256sum baseline/*.py baseline/*.txt baseline/*.md > "$P/baseline_files.sha256")
(cd "$SRC/smolagents" && git remote get-url origin; git describe --tags; git rev-parse HEAD; echo "local changes: $(git status --porcelain | wc -l)") > "$P/smolagents_git"
docker image inspect "$(cat "$HERE/phoenix_image")" --format "{{.Id}} {{json .RepoDigests}}" > "$P/phoenix_image"
PATH="$HOME/.local/bin:$PATH" uv pip freeze > "$P/pip_freeze.txt"
python --version > "$P/python_version"

# The baseline downloads the data files itself at start, from the dataset's main branch; stop here if they changed.
# It also resolves the data dir relative to its repository root, so everything runs from there.
cd "$D" || exit 1
PYTHONPATH="$D/baseline:$D" python -c "from utils import download_context; download_context('$D')" \
  && sha256sum --quiet -c "$HERE/context_files.sha256" \
  || { echo "DABstep's data files could not be downloaded or differ from the recorded ones." >&2; exit 1; }
sha256sum data/context/* > "$P/context_files.sha256"

# Trace collector (Phoenix 7.8.1), as in the recorded run: the baseline sends it OpenTelemetry spans, which
# analysis/check_trace.py compares with our traces. Only the HTTP port is published, and only on localhost.
docker rm -f dabstep-phoenix >/dev/null 2>&1
docker run -d --name dabstep-phoenix --user "$(id -u):$(id -g)" -p 127.0.0.1:6006:6006 \
  -v "$R/phoenix:/phoenix-data" -e PHOENIX_WORKING_DIR=/phoenix-data "$(cat "$HERE/phoenix_image")" > "$R/phoenix_container_id" || exit 1
trap 'docker stop dabstep-phoenix >/dev/null 2>&1' EXIT
for _ in $(seq 60); do curl -sf -o /dev/null http://127.0.0.1:6006/healthz && break; sleep 1; done
curl -sf -o /dev/null http://127.0.0.1:6006/healthz || { echo "Phoenix did not start; see: docker logs dabstep-phoenix" >&2; exit 1; }

# The baseline writes to runs/<model>/<split>/<timestamp> in its checkout; make that the run directory's output/.
OUT="$D/runs/${MODEL//[\/.]/_}/$SPLIT/$TS"
mkdir -p "$(dirname "$OUT")" && ln -sfn "$R/output" "$OUT"
# Replaces the Codex CLI prompt LiteLLM would send; starts with the first sentence of the agent's system prompt.
export CHATGPT_DEFAULT_INSTRUCTIONS="$(cat baseline/chatgpt_instructions.txt)"
[[ "$BACKEND" != openai-api ]] || { export PYTHONPATH="$ROOT/openai-api-route:$PYTHONPATH"; cp "$ROOT/openai-api-route/sitecustomize.py" "$P/openai_api_route.py"; }
python baseline/run.py --model-id "$MODEL" --split "$SPLIT" --concurrency 1 --max-steps 250 --max-tokens 16000 --fixed-interpreter \
  --tasks-ids $PENDING --timestamp "$TS" \
  --model-kwargs "{\"reasoning_effort\": \"$EFFORT\", \"drop_params\": true}" 2>&1 | tee -a "$R/run.log"
code=${PIPESTATUS[0]}
date -u +%FT%TZ > "$R/run_finished_at"
echo "$code" > "$R/run_exit_code"
echo "Run directory: $R (exit $code). Check it: ../check_traces.py $R"
exit "$code"
