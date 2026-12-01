# Output files

!!! abstract "Overview"

    mini-SWE-agent saves run results in JSON format. This page documents the structure of these output files.

## Trajectory files (`.traj.json`)

!!! warning "v2.0 format changes"

    The output format changed in v2.0 (`trajectory_format: mini-swe-agent-1.1`). See the [v2 migration guide](../advanced/v2_migration.md) for more information.

!!! tip "Viewing trajectory files"

    Use the [inspector](inspector.md) to browse trajectory files interactively.

Trajectory files contain the full history of an agent run, including all messages, configuration, and metadata.

### Structure

```json
{
  "info": {
    "model_stats": {
      "instance_cost": 0.05,  // total cost of API calls for this run
      "api_calls": 12  // number of API calls made
    },
    "config": {
      "agent": { ... },  // agent configuration
      "agent_type": "minisweagent.agents.default.DefaultAgent",
      "model": { ... },  // model configuration
      "model_type": "minisweagent.models.litellm_model.LitellmModel",
      "environment": { ... },  // environment configuration
      "environment_type": "minisweagent.environments.local.LocalEnvironment"
    },
    "mini_version": "2.0.0",  // version of mini-SWE-agent used
    "exit_status": "Submitted",  // final status (Submitted, LimitsExceeded, etc.)
    "submission": "..."  // final output/patch submitted by the agent (if any)
  },
  "messages": [  // full conversation history
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."},
    ...
  ],
  "trajectory_format": "mini-swe-agent-1.1"  // format version identifier
}
```


Messages follow the [OpenAI chat format](https://platform.openai.com/docs/api-reference/chat) with an additional `extra` field for mini-SWE-agent metadata. Models may add other fields to messages (e.g., `tool_calls`, `reasoning_content`).

!!! note "Toolcall models"
    When using toolcall-based models (e.g., `LitellmToolcallModel`), the roles differ slightly: assistant messages include `tool_calls` instead of content, and observation messages use `role: "tool"` with a `tool_call_id` field.

```json
// System message (agent instructions)
{"role": "system", "content": "You are a helpful assistant..."}

// User message (task description)
{"role": "user", "content": "Please solve this issue: ..."}

// Assistant message (model response with parsed actions)
{
  "role": "assistant",
  "content": "Let me check the files...\n\n```mswea_bash_command\nls -la\n```",
  "extra": {
    "actions": [{"command": "ls -la"}],  // parsed actions to execute
    "cost": 0.003,  // cost of this API call
    "timestamp": 1706000000.0,  // unix timestamp of when this message was created
    "response": { ... }  // raw API response
  }
}

// Observation message (execution result)
{
  "role": "user",
  "content": "<returncode>0</returncode>\n<output>\nfile1.py\nfile2.py\n</output>",
  "extra": {
    "returncode": 0,
    "timestamp": 1706000001.0
  }
}

// Final message (when agent submits)
{
  "role": "user",
  "content": "",
  "extra": {
    "exit_status": "Submitted",
    "submission": "diff --git a/file.py..."
  }
}
```


Observation messages also carry `start_time`, `end_time` and `duration_s` of the command in `extra`.
With `LitellmModel`, assistant messages carry `extra.response_ms` (provider latency as measured by LiteLLM) and
`extra.rate_limit_headers` (e.g. `x-codex-primary-used-percent` for ChatGPT-subscription usage), and
`info.model_state` records the LiteLLM version and the session id (see `use_session_id`).
Docker environments record the container and the exact image used under `info.environment_state`
(`image.id`, `image.repo_digests`), since tags like `:latest` can move.

## Trace files (`.trace.jsonl`)

`mini-extra swebench` also writes `<instance_id>/<instance_id>.trace.jsonl` for every instance
(set `agent.trace_path` to get one from any other run script).
It is an append-only event log, one JSON object per line, written as events happen (so it survives crashes),
with everything needed to replay a run: the full conversation, every LLM call and every tool call, with timings.

Every event has `event` (its type) and `time` (unix timestamp when it was written). Events, in order:

```json
// Only for SWE-bench: the full dataset instance and how long pulling/starting the container took
{"event": "instance", "instance": {...}, "env_start_time": 1706000000.0, "env_startup_s": 12.3}

// Run configuration (same as `info` in the trajectory file, incl. environment_state)
{"event": "run_start", "info": {...}}

// Every message appended to the conversation, with its position. Together these are exactly `messages`
// in the trajectory file; assistant messages include `tool_calls` and the raw API response in `extra.response`.
{"event": "message", "index": 0, "message": {"role": "system", "content": "..."}}

// One per LLM call. The prompt was messages[:n_input_messages]; the response (or format error)
// is the message at index n_input_messages. `error` is only present if the call raised.
{"event": "llm_call", "step": 1, "n_input_messages": 2,
 "start_time": ..., "end_time": ..., "duration_s": 3.2, "error": {"type": "FormatError", "message": ""}}

// One per executed tool call, in execution order, with the full (untruncated) output.
// `action` is what was passed to the environment; `tool_call_id` links it to the assistant message.
{"event": "tool_call", "step": 1, "action": {"command": "ls -la", "tool_call_id": "call_abc"},
 "start_time": ..., "end_time": ..., "duration_s": 0.04,
 "output": "...", "returncode": 0, "exception_info": ""}

// The command that submits has "submitted": true and the submission as output.
// Unlike the trajectory file, tool calls that ran before it in the same response are kept.
{"event": "tool_call", "step": 30, "action": {...}, "output": "diff --git ...", "returncode": 0, "submitted": true, ...}

// Final state (same as `info` in the trajectory file), also written if the run crashes
{"event": "run_end", "info": {...}, "elapsed_s": 412.5}
```

To replay the tool calls, start a container from `info.environment_state.image` with the `info.config.environment`
settings and run each `tool_call` event's `action` in order.

## `preds.json` format

The predictions file aggregates results from all instances in a format compatible with SWE-bench evaluation:

```json
{
  "owner__repo__123": {  // keyed by instance_id
    "model_name_or_path": "anthropic/claude-sonnet-4-5-20250929",  // model used
    "instance_id": "owner__repo__123",  // SWE-bench instance identifier
    "model_patch": "diff --git a/file.py b/file.py\n..."  // generated patch (unified diff)
  },
  ...
}
```

{% include-markdown "../_footer.md" %}
