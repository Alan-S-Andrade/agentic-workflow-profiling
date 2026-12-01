"""Check a DABstep trace against the Phoenix spans of the same run, and replay its tool calls.
Usage (from ~/DABstep, baseline on PYTHONPATH): check_trace.py <trace.jsonl> <phoenix.db>

Replays with the interpreter recorded in run_start (info.agent.interpreter; fixed_interpreter.py for runs with
--fixed-interpreter, else smolagents 1.3.0's). Two additions over the version in the earlier runs' analysis/ (results are the same for spans and replays those handled):
- The OpenTelemetry SDK keeps at most 128 attributes per span (OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT, not set by the
  baseline) and, when full, drops the oldest. An LLM span stores each input message as separate attributes, so from
  ~40 input messages on (step ~19) Phoenix lost `input.value` (the full prompt) and kept only the last input messages.
  For those calls the prompt is checked as far as Phoenix still allows: it must start with the previous call's prompt
  (which was itself checked), and the input messages Phoenix kept must appear, in order, in it and end it. The raw
  reply (`output.value`, set last) is always there and is compared in full.
- Printed sets come out in a different order in every Python process (hash randomization), so a replayed print of a
  set (or of lines printed in a loop over a set) can differ in order only. Such logs count as the same when they have
  the same lines in any order once each set literal is sorted; these steps are listed."""

import ast
import datetime
import json
import re
import sqlite3
import sys

from smolagents.local_python_executor import LocalPythonInterpreter
from smolagents.models import get_clean_message_list, tool_role_conversions

from constants import ADDITIONAL_AUTHORIZED_IMPORTS
from utils import read_only_open

events = [json.loads(line) for line in open(sys.argv[1])]
kinds = [e["event"] for e in events]
print({k: kinds.count(k) for k in dict.fromkeys(kinds)})
max_steps = next(e for e in events if e["event"] == "run_start")["info"]["agent"]["max_steps"]

messages, prompts = [], []
for e in events:
    if e["event"] == "message":
        messages = messages[: e["index"]] + [e["message"]]
    elif e["event"] == "llm_call" and "n_input_messages" in e:
        prompts.append(messages[: e["n_input_messages"]])
llm = [e for e in events if e["event"] == "llm_call"]
tools = [e for e in events if e["event"] == "tool_call"]
for e in llm:
    print(f"  llm  step {e['step']}: {e['duration_s']:.1f}s finish={e.get('finish_reason')} usage={e.get('usage')} "
          f"stop_cut={e.get('stop_cut')} response_ms={e.get('response_ms') and round(e['response_ms'])} "
          f"used%={e.get('rate_limit_headers', {}).get('x-codex-primary-used-percent')} err={e.get('error')}")
for e in tools:
    print(f"  tool step {e['step']}: {e['duration_s']:.2f}s code={len(e['code'])}ch out={len(e.get('output', ''))}ch "
          f"logs={len(e.get('execution_logs') or '')}ch final={e.get('is_final_answer')} err={e.get('error', {}).get('type')}")

db = sqlite3.connect(f"file:{sys.argv[2]}?mode=ro", uri=True)
# only the spans of this task's run (tasks run one at a time); Phoenix stores naive UTC timestamps
utc = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
window = (utc(events[0]["time"]), utc(events[-1]["time"]))
spans = [json.loads(a) for (a,) in db.execute(
    "select attributes from spans where span_kind='LLM' and start_time between ? and ? order by start_time", window)]
assert len(spans) == len(llm), (len(spans), len(llm))
full, partial = 0, []
for i, (span, prompt, call) in enumerate(zip(spans, prompts, llm)):
    if "input" in span:
        phoenix_in = json.loads(span["input"]["value"])["messages"]
        expected = json.loads(json.dumps(get_clean_message_list(phoenix_in, role_conversions=tool_role_conversions)))
        assert prompt == expected, f"call {i}: prompt rebuilt from trace != Phoenix input"
        full += 1
    else:  # attributes dropped by the 128-attribute span limit
        assert i > 0 and call["step"] < max_steps, f"call {i}: no Phoenix input"  # the fallback call has a new prompt
        assert prompt[: len(prompts[i - 1])] == prompts[i - 1], f"call {i}: prompt doesn't extend the previous one"
        kept = [m["message"]["content"] for m in span["llm"]["input_messages"]
                if m and isinstance(m.get("message", {}).get("content"), str)]
        text, pos = "\x00".join(m["content"] for m in prompt), 0
        for k, content in enumerate(kept):
            found = text.find(content, pos)
            assert found >= 0, f"call {i}: input message {k} that Phoenix kept is not in the trace's prompt"
            pos = found + len(content)
        assert pos == len(text), f"call {i}: Phoenix's last input message doesn't end the trace's prompt"
        partial.append((i, len(kept)))
    if "error" in call:  # failed call: no reply on either side
        assert "output" not in span and "response" not in call, f"call {i}"
        continue
    phoenix_out = json.loads(span["output"]["value"])["content"]
    assert call["response"]["choices"][0]["message"]["content"] == phoenix_out, f"call {i}: raw reply differs"
    assert phoenix_out.startswith(call["agent_content"]) and call["stop_cut"] == (phoenix_out != call["agent_content"])
if not partial:
    print(f"prompts and raw replies of all {len(llm)} LLM calls match Phoenix")
else:
    print(f"raw replies of all {len(llm)} LLM calls match Phoenix; prompts: {full} match Phoenix in full, "
          f"{len(partial)} (calls {partial[0][0]}-{partial[-1][0]}) checked against the {min(n for _, n in partial)}-"
          f"{max(n for _, n in partial)} last input messages Phoenix kept (128-attribute span limit)")


def same_up_to_order(a, b):
    """Logs that differ only in set order: the same lines, in any order (a loop over a set prints its lines in set
    order), once each set literal in a line is sorted."""
    def sort_sets(m):
        try:
            v = ast.literal_eval(m.group(0))
        except (ValueError, SyntaxError):
            return m.group(0)
        return repr(sorted(v, key=repr)) if isinstance(v, set) else m.group(0)
    norm = lambda logs: sorted(re.sub(r"\{[^{}]*\}", sort_sets, line) for line in logs.splitlines())
    return norm(a) == norm(b)


# replay with the interpreter the run used (run_start records it; traces from before that field: 1.3.0's)
used = next(e for e in events if e["event"] == "run_start")["info"]["agent"].get("interpreter")
if used and "fixed_interpreter" in used:
    from fixed_interpreter import NAME, FixedPythonInterpreter
    assert used == NAME, used
    interp = FixedPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
else:
    interp = LocalPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
print("replaying with:", type(interp).__module__, type(interp).__name__)
interp.static_tools.update({"open": read_only_open})
state, reordered = {}, []
for t in tools:
    try:
        output, logs, final = interp(t["code"], state)
        assert "error" not in t, t["error"]
        if logs != t["execution_logs"] and same_up_to_order(logs, t["execution_logs"]):
            reordered.append(t["step"])
            logs = t["execution_logs"]
        assert (str(output), logs, final) == (t["output"], t["execution_logs"], t["is_final_answer"]), f"step {t['step']}"
    except AssertionError:
        raise
    except Exception as e:
        assert t.get("error", {}).get("type") == type(e).__name__, (t["step"], e)
print(f"replayed all {len(tools)} tool calls: same outputs/errors"
      + (f" (step {', '.join(map(str, reordered))}: printed sets in another order)" if reordered else ""))
end = events[-2] if kinds[-1] == "score" else events[-1]
print("run_end:", {k: end[k] if k != "answer" else str(end[k])[:80] for k in ("answer", "error", "n_steps", "elapsed_s")},
      "| steps:", [(s["step"], s["error"] and s["error"]["type"]) for s in end["steps"]])
