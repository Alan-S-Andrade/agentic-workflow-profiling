# Trace files (`traces/<task_id>.trace.jsonl`)

`baseline/run.py` writes one trace per task next to `answers.jsonl` (`runs/<model>/<split>/<timestamp>/traces/`),
written by `baseline/tracing.py`. It is an append-only event log, one JSON object per line, written as events happen
(so it survives crashes), with everything needed to replay a run: the exact prompt and full response of every LLM
call and every executed code action with its output, with timings. It complements the Phoenix (OpenTelemetry) spans.

Every event has `event` (its type) and `time` (unix time when it was written). Events, in order:

```json
// The task (incl. the answer for the dev split), the full task prompt given to agent.run, and the data dir
{"event": "task", "task": {...}, "prompt": "...", "ctx_path": "data/context"}

// Configuration: agent (class, max_steps, authorized_imports, tools, system_prompt, interpreter), model (model_id,
// max_tokens, kwargs incl. litellm_session_id and reasoning_effort), CHATGPT_DEFAULT_INSTRUCTIONS, versions.
// interpreter: what ran the agent's code, "smolagents.local_python_executor.LocalPythonInterpreter" (1.3.0, as
// published) or, with run.py --fixed-interpreter, fixed_interpreter.NAME (traces from before this field: 1.3.0).
{"event": "run_start", "info": {...}}

// Messages as sent to LiteLLM. Before each llm_call, the messages that differ from the previous call's are traced
// (normally only the new ones). To rebuild: on each message event, messages = messages[:index] + [message];
// an llm_call's prompt is then messages[:n_input_messages].
{"event": "message", "index": 0, "message": {"role": "system", "content": "..."}}

// One per model call (incl. retried attempts, and the fallback answer after max_steps, where step == max_steps).
// request: all other litellm.completion arguments (stop, max_tokens, model kwargs; api_key redacted).
// response: the full raw LiteLLM response, taken before the stop cut (for a streamed reply: the text received up to the
// chunk holding the stop sequence). agent_content: the text the agent kept (cut at the first stop sequence if the
// provider didn't apply `stop`; stop_cut says whether that happened).
// usage incl. reasoning_tokens and cached_tokens; response_ms and rate_limit_headers (ChatGPT usage %) from LiteLLM.
// error is only present if the call raised.
// client_stop: only if the provider can't apply `stop` (chatgpt/), so custom_litellm streamed the reply (request still
// shows the `stop` the agent asked for): closed_at_stop_sequence, time_to_first_token_s, time_to_stop_s (seconds from
// the request) and usage_from_backend. When the stream was closed early the backend never sends usage: usage is then
// LiteLLM's local count of the prompt and the received text, and reasoning_tokens/cached_tokens are null (unknown).
{"event": "llm_call", "step": 0, "start_time": ..., "end_time": ..., "duration_s": 12.3, "n_input_messages": 2,
 "request": {...}, "finish_reason": "stop", "usage": {...}, "response_ms": 12000.1, "rate_limit_headers": {...},
 "client_stop": {...}, "response": {...}, "agent_content": "Thought: ...\nCode:\n```py\n...\n```", "stop_cut": true}

// One per executed code action, in order. `output` is str() of the value of the last expression (the final
// answer if is_final_answer) and execution_logs the printed output, both as the agent got them.
// On failure: error, and print_outputs (printed before the failure; the agent may only see the error).
// print_outputs_untruncated: only if smolagents cut the printed output before showing it to the agent.
{"event": "tool_call", "step": 0, "tool": "python_interpreter", "code": "...", "start_time": ..., "end_time": ...,
 "duration_s": 0.4, "output": "...", "output_type": "NoneType", "execution_logs": "...", "is_final_answer": false}

// Final state, also written if the run crashes: answer, n_steps, per-step timing and errors (e.g. parsing or
// execution errors, AgentMaxStepsError) and the total time
{"event": "run_end", "answer": "...", "error": null, "n_steps": 6, "steps": [...], "elapsed_s": 187.0}

// Dev split only: the official scorer's result
{"event": "score", "task_id": "...", "agent_answer": "...", "answer": "...", "score": true, "level": "hard"}
```

To replay the tool calls, run each `tool_call` event's `code` in order in one fresh
`LocalPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})` (with `open` replaced by `utils.read_only_open`),
from the repo root so that `ctx_path` resolves to the same data files.
