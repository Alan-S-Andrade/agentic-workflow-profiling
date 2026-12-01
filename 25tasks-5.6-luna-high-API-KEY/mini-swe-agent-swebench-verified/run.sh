#!/usr/bin/env bash
# Collect mini-SWE-agent traces on SWE-bench Verified with chatgpt/gpt-5.6-luna (LiteLLM ChatGPT OAuth), reasoning
# effort high, 1 worker: the settings of 25tasks-5.6-luna-high.
#   [BACKEND=openai-api] [NO_CHEAT=1] [NETWORK=off] ./run.sh START:STOP [RUN_NAME]   (see ../README.md)
# START:STOP is a slice of the fixed seed-42 order (instances-seed42.txt). 0:25 are the instances already collected, so
# 25:50 are the next 25. RUN_NAME defaults to swebench-START-STOP-gpt-5.6-luna-high. The same command finishes an
# interrupted run: instances already in preds.json are kept, the interrupted one starts over.
# Run it in tmux:  tmux new -s swebench './run.sh 25:50'
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; ROOT="$(dirname "$HERE")"; SRC="$ROOT/src"
EFFORT=high
BACKEND="${BACKEND:-chatgpt}"
case "$BACKEND" in
  chatgpt) MODEL=chatgpt/gpt-5.6-luna SUFFIX=gpt-5.6-luna-high ;;
  openai-api) MODEL=openai/responses/gpt-5.6-luna SUFFIX=gpt-5.6-luna-high-openai-api
    grep -qE '^\s*OPEN(AI)?_API_KEY=' "${OPENAI_API_ENV_FILE:-$HOME/.env}" || { echo "No OPEN_API_KEY in ~/.env." >&2; exit 1; } ;;
  *) echo "BACKEND must be chatgpt or openai-api." >&2; exit 1 ;;
esac
NO_CHEAT="${NO_CHEAT:-0}"   # 1: end the prompt with Terminal-Bench's sentence against online solutions
[[ "$NO_CHEAT" == 0 || "$NO_CHEAT" == 1 ]] || { echo "NO_CHEAT must be 0 or 1." >&2; exit 1; }
[[ "$NO_CHEAT" == 0 ]] || SUFFIX="$SUFFIX-nocheat"
NETWORK="${NETWORK:-on}"   # off: the containers have no network (the model is called from the host, not from them)
[[ "$NETWORK" == on || "$NETWORK" == off ]] || { echo "NETWORK must be on or off." >&2; exit 1; }
[[ "$NETWORK" == on ]] || SUFFIX="$SUFFIX-nonet"
[[ "${1:-}" =~ ^([0-9]+):([0-9]+)$ ]] && (( BASH_REMATCH[1] < BASH_REMATCH[2] )) || { sed -n '2,9s/^# \?//p' "$0" >&2; exit 1; }
SLICE="$1"; NAME="${2:-swebench-${SLICE/:/-}-$SUFFIX}"; R="$ROOT/runs/$NAME"
[[ -x "$SRC/venv-mini-swe-agent/bin/mini-extra" ]] || { echo "Run ../setup.sh swebench first." >&2; exit 1; }
[[ "$BACKEND" != chatgpt || -f "${CHATGPT_TOKEN_DIR:-$HOME/.config/litellm/chatgpt}/auth.json" ]] || { echo "No ChatGPT login (see ../README.md)." >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not reachable; try:  sg docker -c \"$0 $*\"" >&2; exit 1; }
mkdir -p "$ROOT/runs"
exec 9> "$ROOT/runs/.$NAME.lock"   # released when the run ends, however it ends
flock -n 9 || { echo "$R is being run already." >&2; exit 1; }
if [[ -f "$R/slice" ]]; then
  [[ "$(cat "$R/slice")" == "$SLICE" ]] || { echo "$R holds slice $(cat "$R/slice"); choose another RUN_NAME." >&2; exit 1; }
  [[ "$(cat "$R/run_exit_code" 2>/dev/null)" != 0 ]] || { echo "$R is already finished." >&2; exit 1; }
  echo "resumed $(date -u +%FT%TZ)" >> "$R/run_resumed"; rm -f "$R/run_exit_code" "$R/run_finished_at"
else
  [[ ! -e "$R" ]] || { echo "$R exists but is not a run directory." >&2; exit 1; }
  mkdir -p "$R/provenance" && echo "$SLICE" > "$R/slice" && echo "$BACKEND" > "$R/backend" && echo "$NO_CHEAT" > "$R/no_cheat" && echo "$NETWORK" > "$R/network" && cp "$0" "$R/run.sh"
  cp "$SRC/mini-swe-agent/docs/usage/output_files.md" "$R/OUTPUT_FILES.md"
  date -u +%FT%TZ > "$R/run_started_at"
fi
source "$SRC/venv-mini-swe-agent/bin/activate"
(
  cd "$SRC/mini-swe-agent" || exit
  git rev-parse HEAD > "$R/provenance/git_head"
  git status --porcelain > "$R/provenance/git_status"
  # all uncommitted changes, new files included, without touching the checkout's index
  export GIT_INDEX_FILE="$(mktemp -u)"; git read-tree HEAD; git add -A; git diff --cached HEAD > "$R/provenance/uncommitted.diff"; rm -f "$GIT_INDEX_FILE"
)
PATH="$HOME/.local/bin:$PATH" uv pip freeze > "$R/provenance/pip_freeze.txt"
docker version --format '{{.Server.Version}}' > "$R/provenance/docker_version"
uname -a > "$R/provenance/host"
export HF_HOME="$SRC/hf-cache"
[[ "$(cat "$R/backend" 2>/dev/null || echo chatgpt)" == "$BACKEND" ]] || { echo "$R was started with another BACKEND." >&2; exit 1; }
[[ "$(cat "$R/no_cheat" 2>/dev/null || echo 0)" == "$NO_CHEAT" ]] || { echo "$R was started with another NO_CHEAT." >&2; exit 1; }
[[ "$(cat "$R/network" 2>/dev/null || echo on)" == "$NETWORK" ]] || { echo "$R was started with another NETWORK." >&2; exit 1; }
NET=()
[[ "$NETWORK" == on ]] || NET=(-c 'environment.run_args=["--rm", "--network=none"]')
PROMPT=()
if [[ "$NO_CHEAT" == 1 ]]; then
  MSWEA_SILENT_STARTUP=1 python "$HERE/no_cheat_overlay.py" > "$R/provenance/no_cheat.yaml" || { echo "Could not write the NO_CHEAT overlay." >&2; exit 1; }
  PROMPT=(-c "$R/provenance/no_cheat.yaml")
fi
ROUTE=()
if [[ "$BACKEND" == openai-api ]]; then
  export PYTHONPATH="$ROOT/openai-api-route"; cp "$ROOT/openai-api-route/sitecustomize.py" "$R/provenance/openai_api_route.py"
  ROUTE=(-c "model.model_name=$MODEL")
fi
cd "$R" || exit 1
mini-extra swebench --subset verified --split test --shuffle --slice "$SLICE" -w 1 \
  -c swebench.yaml -c swebench_chatgpt.yaml "${PROMPT[@]}" "${NET[@]}" -c "model.model_kwargs.reasoning_effort=$EFFORT" "${ROUTE[@]}" -o "$R"
code=$?
date -u +%FT%TZ > "$R/run_finished_at"
echo "$code" > "$R/run_exit_code"
echo "Run directory: $R (exit $code). Check it: ../check_traces.py $R   Evaluate it: ./eval.sh $R"
exit "$code"
