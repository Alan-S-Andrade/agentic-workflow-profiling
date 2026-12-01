# 25 tasks, gpt-5.6-luna, reasoning effort high, OpenAI API key

The same 25 + 25 tasks as `../25tasks-5.6-luna-high`, with the same agents, code and settings (rebuilt from that
folder's `provenance/`), but through the OpenAI API with an API key instead of the ChatGPT Plus
subscription. Run on the same Chameleon node, one task at a time. Layout, file formats and check scripts are the same
as in that folder. The collection code (`trace-collection/`) is not in this repository; what it changes is in each
run's `provenance/`.

| | mini-swe-agent-swebench-verified/ | dabstep/ |
|---|---|---|
| Agent | mini-SWE-agent v2.4.6 (+ JSONL tracing) | DABstep's smolagents 1.3.0 CodeAgent baseline (+ tracing) |
| Tasks | the same 25 instances | the same 25 tasks |
| Model | `openai/responses/gpt-5.6-luna`, `reasoning_effort: high`, Responses API | the same |
| When (UTC, 2026-12-01) | 06:23:41 - 06:58:43 (exit 0) | 06:58:43 - 07:39:01 (exit 0) |
| Result | 25/25 submitted; 19/25 resolved (official harness; gold check 25/25) | 25/25 answered (answers of this split are hidden) |
| LLM calls / tool calls | 382 / 636 | 216 (1 failed, see below) / 209 |
| LLM time / tool time | 1848 s / 141 s | 2131 s / 272 s |

## Settings that differ from 25tasks-5.6-luna-high
1. **Route**: api.openai.com with an API key instead of chatgpt.com with the subscription.
   `provenance/openai_api_route.py` of each run makes
   the request bodies match the subscription's: system prompt in `instructions`, `store: false`, no
   `parallel_tool_calls`, encrypted reasoning included, the session id as `prompt_cache_key`. The key is in no file. Remaining
   differences: the SWE-bench calls are not streamed (the subscription route streams internally), the cache key is in
   the body, and item 3.
2. **SWE-bench containers have no network** (`run_args ["--rm", "--network=none"]`; the subscription run had network).
   The agent tried to fetch upstream code or search GitHub in at least 8 of 25 tasks (12193, 13012, 14631, 15930, 4551, 5262,
   7440, 9281); each of those attempts failed with "Temporary failure in name resolution". In the subscription run it looked up
   upstream code in 6 tasks (11749, 15930, 4551, 5262, 7440, 14248). DABstep needs no network: none of its code
   actions uses it in either run, so DABstep is unchanged.
3. LiteLLM sends earlier assistant messages back with the label `phase: "commentary"` on the API route (270 of 357
   messages in this run's last SWE-bench prompts); the subscription route does not have the label. Otherwise the
   request items and their order are identical (checked by converting every final prompt both ways). DABstep's history
   is plain text, so it has no such label.
4. DABstep has one code change since the recorded run, `provenance/misplaced_jumps.patch` (only affects code
   that used to crash the task; no code action of this run triggered it).

## Fields
Every field of the subscription traces is here except the ones that backend supplies: the `x-codex-*` headers and
`usage.attribution`. New here: `x-ratelimit-*` headers, `billing`, `usage.cost`, `phase` and
`openai_responses_replay` (LiteLLM's description of the reply's item order), in the assistant messages / calls.
Absent in this run because it did not occur: command timeouts (`exception`, `exception_type`). `checks/` has the
outputs: `check_traces.txt` (all 50 traces complete), `compare_fields.txt`, `replay.txt`, `numbers.txt`.

Replay (offline, no model calls): the code and commands of all 25 DABstep and 20 SWE-bench traces reproduced the
recorded outputs; 5 SWE-bench traces (13012, 14493, 14631, 14672, 4551) differ in the order of lines only (Django's
parallel test output, set order), which varies from run to run; all submitted patches are identical.
DABstep: all 25 traces match Phoenix and replay (`analysis/check_trace_logs/`).

## Timing
Every LLM call and tool call has start, end and duration (client-side wall clock, NTP-synchronized): 1018 + 425 calls,
none missing, inconsistent or overlapping; LLM + tool time is 99.9% of the task time in both benchmarks. LLM time is
the whole request (network, queue, hidden reasoning, decode) and can't be split. SWE-bench has no time to first token
(not streamed), DABstep has it for every call that returned. SWE-bench tool times include about 70 ms of fixed
overhead (`docker exec` and starting the shell). DABstep's LLM times include up to 0.14 s of our own work after the
reply; use `client_stop.time_to_stop_s` for exact values. Against the subscription, at the same output length:
about 10.3 instead of 18.0 ms per output token (SWE-bench), 11.5 instead of 18.3 ms per visible token (DABstep).

## Things to know
- Not comparable one to one with the subscription run on solved tasks: 21/25 resolved there, 19/25 here, 18 in both.
  Only there: pylint-4551, scikit-learn-14629, sympy-14248 (4551 and 14248 are two of the tasks where the agent had
  found the fix online). Only here: django-15916. One run each, so this is not evidence of a difference by itself.
- DABstep task 2550, step 11: one LLM call failed (`MidStreamFallbackError`, OpenAI's usage-policy
  check flagged the prompt, which is ordinary fee-analysis code). The agent recorded it and went on; the task ended with an answer. The trace has the error and
  its 15.4 s (included in the LLM time); the failed call has no reply, usage or `client_stop`.
- DABstep: 6 replies had no code block (the model ended the turn after its "Thought"; subscription run: 1). They are
  in the traces as received. Nothing was cut: these calls were not closed by the stop
  handling, and the text is exactly as long as LiteLLM's record of the reply's parts.
- 172 of 216 DABstep calls are closed by the client at a stop sequence, so the backend never sends their usage: their
  token counts are local estimates without hidden reasoning or cache information.
- Cost at list price: SWE-bench $0.44 (exact). DABstep about $0.6 (estimate: the closed calls' hidden reasoning and
  cache discounts are unknown; see OpenAI's usage page).
