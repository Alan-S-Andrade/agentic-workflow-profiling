#!/usr/bin/env bash
# DABstep with Adyen's official baseline (~/DABstep/baseline: smolagents 1.3.0 CodeAgent), 1 worker,
# chatgpt/gpt-5.6-luna via ChatGPT OAuth (LiteLLM), reasoning_effort=high.
# Changes from the first run (~/runs/trials/dabstep25-gpt56luna-high), 1-3 as in ~/runs/trials/dabstep25-gpt56luna-high-stopfix:
#  - --max-tokens 16000 (published: 3000). For this model the cap includes the hidden reasoning, which often used all
#    3000 tokens, leaving an empty reply.
#  - Stop sequences: chatgpt/ can't apply them, so baseline/custom_litellm.py streams the reply and closes it at the
#    first one (before, the model kept writing invented steps until the cap). Usage for those calls is a local estimate.
#  - Also stops at "<end_code" without the ">" (the model sometimes writes that and keeps going).
#  - Instructions (baseline/chatgpt_instructions.txt, sent as the Responses API `instructions`): the first sentence of
#    the agent's system prompt, as before, plus a paragraph saying that the code blocks it writes are run and their
#    output comes back, and that it must read the files with code instead of guessing.
# Tasks: ./tasks.txt from split ./split (default: the same 25 of the 450 tasks as the earlier runs, random.Random(42).sample).
#    The instructions were first tried on 7 of them: ~/runs/trials/dabstep7-gpt56luna-high-instr.
#  - --max-steps 250 (published baseline and the earlier runs: 10), the same step limit as the mini-SWE-agent runs.
#    With 10, 11 of 25 tasks ran out of steps in ~/runs/trials/dabstep25-gpt56luna-high-instr.
#  - --fixed-interpreter (published baseline and the earlier runs: smolagents 1.3.0's interpreter): the agent's code runs
#    in baseline/fixed_interpreter.py, 1.3.0's interface around smolagents v1.26.0's evaluator plus fixes for
#    return/break/continue inside try. 1.3.0's interpreter got ordinary Python wrong (e.g. `continue` in a for loop).
#    See provenance/changes.md, change 6.
# Traces: Phoenix 7.8.1 (the baseline's OpenInference/OpenTelemetry collector) stores every span in ./phoenix/phoenix.db.
# Start it detached with:  tmux new-session -d -s <name> "sg docker -c $PWD/run.sh"
set -uo pipefail
R=$(dirname "$(realpath "$0")")
SPLIT=$(cat "$R/split")
TS=$(date +%s)
echo "$TS" > "$R/timestamp"
date -u +%FT%TZ > "$R/run_started_at"

# Trace collector. Only the HTTP port is published, and only on localhost: the image's gRPC receiver
# listens on all interfaces and has no auth, so it stays unpublished (the baseline exports over HTTP).
mkdir -p "$R/phoenix"
docker rm -f dabstep-phoenix >/dev/null 2>&1
docker run -d --name dabstep-phoenix --user "$(id -u):$(id -g)" -p 127.0.0.1:6006:6006 \
  -v "$R/phoenix:/phoenix-data" -e PHOENIX_WORKING_DIR=/phoenix-data \
  arizephoenix/phoenix:version-7.8.1-nonroot > "$R/phoenix_container_id"
for _ in $(seq 60); do curl -sf -o /dev/null http://127.0.0.1:6006/healthz && break; sleep 1; done

# The baseline resolves the data dir relative to its repo root, so it must run from there.
cd /home/cc/DABstep
source .venv/bin/activate
export PYTHONPATH=/home/cc/DABstep
# Replaces the Codex CLI prompt LiteLLM would send; starts with the first sentence of the agent's system prompt.
export CHATGPT_DEFAULT_INSTRUCTIONS="$(cat baseline/chatgpt_instructions.txt)"
# drop_params: kept as in the first run (stop sequences are no longer sent to chatgpt/; custom_litellm applies them).
python baseline/run.py --model-id chatgpt/gpt-5.6-luna --split "$SPLIT" --concurrency 1 --max-steps 250 --max-tokens 16000 --fixed-interpreter \
  --tasks-ids $(cat "$R/tasks.txt") --timestamp "$TS" \
  --model-kwargs '{"reasoning_effort": "high", "drop_params": true}' 2>&1 | tee "$R/run.log"
code=${PIPESTATUS[0]}
ln -sfn "/home/cc/DABstep/runs/chatgpt_gpt-5_6-luna/$SPLIT/$TS" "$R/output"

docker stop dabstep-phoenix >/dev/null
date -u +%FT%TZ > "$R/run_finished_at"
echo "$code" > "$R/run_exit_code"
exit "$code"
