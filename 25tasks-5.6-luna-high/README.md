# 25 tasks, gpt-5.6-luna, reasoning effort high

Traces of two agentic workloads, 25 tasks each, run on a Chameleon bare-metal node (CHI@NCAR, Ubuntu 22.04).
Both used the model `chatgpt/gpt-5.6-luna` through LiteLLM's ChatGPT provider (ChatGPT Plus OAuth), with
`reasoning_effort: high`, one task at a time. The traces record every LLM call (prompt, raw reply, timing, token
usage, rate-limit headers) and every tool call (command or code, output, timing) and are complete enough to replay
a run.

| | mini-swe-agent-swebench-verified/ | dabstep/ |
|---|---|---|
| Agent | mini-SWE-agent v2.4.6 (+ JSONL tracing) | DABstep's smolagents 1.3.0 CodeAgent baseline (+ tracing) |
| Tasks | SWE-bench Verified, 25 random instances (`--shuffle`, seed 42) | DABstep default split, 25 random tasks (seed 42) |
| Tools | bash in the instance's Docker container | Python code actions in the agent's interpreter |
| Step limit | 250 | 250 (baseline: 10) |
| When (UTC) | 2026-11-25 00:12 - 01:10 | 2026-11-26 02:12 - 03:10 |
| Result | 25/25 submitted; 21/25 resolved (official harness) | 25/25 ended with a computed final_answer (answers of this split are hidden, not scored) |
| LLM calls / tool calls | 411 / 665 | 189 / 188 |

## Layout
- `mini-swe-agent-swebench-verified/`
  - `<instance_id>/<instance_id>.trace.jsonl`: the trace (events instance, run_start, message, llm_call,
    tool_call, run_end), and `<instance_id>.traj.json`: mini-SWE-agent's own trajectory file.
    Format: `OUTPUT_FILES.md`.
  - `preds.json`: the 25 patches. `eval/`: SWE-bench harness run (`run_eval.sh`, `reports/`, per-instance `logs/`),
    on the predictions and, as an environment check, on the gold patches (25/25 resolved).
  - `run.sh`: the exact command. `provenance/`: git head, uncommitted changes to mini-SWE-agent (`uncommitted.diff`,
    including the tracing and the `swebench_chatgpt.yaml` model config), pip freeze, Docker version, host.
- `dabstep/`
  - `output/traces/<task_id>.trace.jsonl`: the trace (events task, run_start, message, llm_call, tool_call,
    run_end). Format: `provenance/TRACES.md`. `output/answers.jsonl`: the 25 answers. `output/config.yaml`.
  - `run.sh`: the exact command. `provenance/`: changes to the baseline (`changes.md`, `dabstep_baseline.diff`),
    the added files (tracing, LiteLLM wrapper, fixed interpreter), versions and hashes.
  - `analysis/`: per-task summary, checks of every trace against Phoenix and by replaying its code, and
    comparisons with earlier runs (`analysis/README.md`).

## Changes from the published setups that matter for reading the traces
- mini-SWE-agent: the ChatGPT provider's default Codex CLI instructions are replaced with the agent's system prompt,
  and a session id is sent so the backend's prompt cache works.
- DABstep (details and reasons in `dabstep/provenance/changes.md`):
  - Stop sequences are applied client-side, because the ChatGPT backend ignores `stop`.
  - `max_tokens` is 16000, and a short instruction text replaces the Codex CLI prompt.
  - `max_steps` is 250 instead of 10.
  - The agent's code runs in smolagents v1.26.0's evaluator behind the 1.3.0 interface (`--fixed-interpreter`),
    because smolagents 1.3.0's interpreter computes ordinary Python wrongly, e.g. `continue`, `and`/`or`,
    generator expressions and f-string formats.
- DABstep token counts: most calls are closed by the client at a stop sequence. For those calls the trace has
  local estimates (no reasoning or cached tokens), because the backend never sends their usage.

Not included: the Phoenix trace database of the DABstep run (the same spans, 27 MB) and log files.
