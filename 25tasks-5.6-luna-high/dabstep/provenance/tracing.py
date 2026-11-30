"""Append-only JSONL trace of one task: the exact prompt and full response of every LLM call and every executed
code action ("tool call") with its output, with timings. Format: see TRACES.md."""

import contextvars
import json
import os
import sys
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

import litellm
from smolagents import local_python_executor

import custom_litellm  # noqa: F401  installs its litellm.completion wrapper (client-side stop) before we wrap it

# The LLM call in progress in this thread, filled in by the litellm.completion wrapper below. smolagents'
# LiteLLMModel only hands the message back, not the response with its usage details, finish reason and headers.
_llm_call = contextvars.ContextVar("traced_llm_call", default=None)
_completion = litellm.completion


def _traced_completion(*args, **kwargs):
    if (record := _llm_call.get()) is not None:
        record["request"] = kwargs
    response = _completion(*args, **kwargs)
    if record is not None:
        record["response"] = _response_fields(response)  # now: the agent later edits the message (stop cut)
    return response


litellm.completion = _traced_completion  # smolagents looks it up on the module at call time


def _error(e: BaseException) -> dict:
    return {"type": type(e).__name__, "message": str(e)}


def _jsonable(value):
    return json.loads(json.dumps(value, default=repr))


def _response_fields(response) -> dict:
    choice, usage = response.choices[0], response.usage
    hidden = getattr(response, "_hidden_params", None) or {}
    headers = hidden.get("additional_headers") or {}
    try:
        dump = response.model_dump(mode="json")
    except Exception:
        dump = repr(response)
    return {
        "finish_reason": choice.finish_reason,
        "usage": {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "reasoning_tokens": getattr(usage.completion_tokens_details, "reasoning_tokens", None),
            "cached_tokens": getattr(usage.prompt_tokens_details, "cached_tokens", None),
        },
        "response_ms": hidden.get("_response_ms"),
        # Only for replies streamed by custom_litellm because the provider can't apply `stop`
        **({"client_stop": hidden["client_stop"]} if "client_stop" in hidden else {}),
        "rate_limit_headers": {
            k.removeprefix("llm_provider-"): v
            for k, v in headers.items()
            if ("ratelimit" in k or "x-codex-" in k) and "turn-state" not in k
        },
        "response": dump,
    }


class TaskTracer:
    def __init__(self, path: Path, agent):
        self.path, self.agent = path, agent
        self.sent: list[dict] = []  # messages as last sent, to trace only the ones that changed
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)

    def event(self, event: str, **data) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event": event, "time": time.time(), **data}, default=repr) + "\n")

    def _trace_messages(self, messages: list) -> None:
        messages = _jsonable(messages)
        same = 0
        while same < min(len(self.sent), len(messages)) and self.sent[same] == messages[same]:
            same += 1
        for index in range(same, len(messages)):
            self.event("message", index=index, message=messages[index])
        self.sent = messages

    @contextmanager
    def llm_call(self):
        """Around one model call; the model sets record["agent_content"] to the text the agent keeps."""
        record = {"step": self.agent.step_number, "start_time": time.time()}
        token = _llm_call.set(record)
        try:
            yield record
        except BaseException as e:
            record["error"] = _error(e)
            raise
        finally:
            _llm_call.reset(token)
            record["end_time"] = time.time()
            record["duration_s"] = record["end_time"] - record["start_time"]
            request, response = record.pop("request", None), record.pop("response", None)
            if request is not None:
                messages = request.get("messages") or []
                self._trace_messages(messages)
                record["n_input_messages"] = len(messages)
                record["request"] = {
                    k: ("<redacted>" if k == "api_key" and v else v) for k, v in request.items() if k != "messages"
                }
            if response is not None:
                record |= response
            self.event("llm_call", **record)


class TracedExecutor:
    """Wraps the agent's python executor; everything else is delegated to it."""

    def __init__(self, executor, tracer: TaskTracer):
        self._executor, self._tracer = executor, tracer

    def __getattr__(self, name):
        return getattr(self._executor, name)

    def __call__(self, code_action: str, additional_variables: dict):
        record = {
            "step": self._tracer.agent.step_number,
            "tool": "python_interpreter",
            "code": code_action,
            "start_time": time.time(),
        }
        try:
            output, logs, is_final_answer = self._executor(code_action, additional_variables)
            record |= {
                "output": str(output),
                "output_type": type(output).__name__,
                "execution_logs": logs,
                "is_final_answer": is_final_answer,
            }
            return output, logs, is_final_answer
        except BaseException as e:
            record["error"] = _error(e)
            raise
        finally:
            record["end_time"] = time.time()
            record["duration_s"] = record["end_time"] - record["start_time"]
            # fixed_interpreter.FixedPythonInterpreter keeps it on the executor; 1.3.0's interpreter in a module global
            printed = getattr(self._executor, "last_print_outputs", None)
            if printed is None:
                printed = local_python_executor.PRINT_OUTPUTS
            if "error" in record:
                # What the code printed before failing; the agent may only see the error message
                record["print_outputs"] = printed
            elif len(printed) > local_python_executor.MAX_LEN_OUTPUT:
                # smolagents cuts print output at MAX_LEN_OUTPUT before the agent sees it
                record["print_outputs_untruncated"] = printed
            self._tracer.event("tool_call", **record)


def _interpreter_name(agent) -> str:
    executor = getattr(agent.python_executor, "_executor", agent.python_executor)  # unwrap TracedExecutor
    return getattr(sys.modules.get(type(executor).__module__), "NAME", None) or \
        f"{type(executor).__module__}.{type(executor).__name__}"


def _run_info(agent) -> dict:
    model = agent.model
    return {
        "agent": {
            "class": f"{type(agent).__module__}.{type(agent).__name__}",
            "max_steps": agent.max_steps,
            "authorized_imports": agent.authorized_imports,
            "tools": list(agent.tools),
            "system_prompt": agent.system_prompt,
            "interpreter": _interpreter_name(agent),
        },
        "model": {
            "class": f"{type(model).__module__}.{type(model).__name__}",
            "model_id": model.model_id,
            "api_base": model.api_base,
            "max_tokens": getattr(model, "max_tokens", None),
            "kwargs": model.kwargs,
        },
        "chatgpt_default_instructions": os.environ.get("CHATGPT_DEFAULT_INSTRUCTIONS"),
        "versions": {p: version(p) for p in ("smolagents", "litellm")} | {"python": sys.version},
    }


def _step_summary(log) -> dict:
    return {
        "step": getattr(log, "step", None),
        "start_time": getattr(log, "start_time", None),
        "end_time": getattr(log, "end_time", None),
        "duration_s": getattr(log, "duration", None),
        "error": _error(log.error) if getattr(log, "error", None) else None,
    }


@contextmanager
def trace_task(path: Path, agent, task: dict, prompt: str, **extra):
    """Trace one agent.run; set result["answer"] inside the block."""
    tracer = TaskTracer(path, agent)
    agent.model.tracer = tracer
    agent.python_executor = TracedExecutor(agent.python_executor, tracer)
    tracer.event("task", task=dict(task), prompt=prompt, **extra)
    tracer.event("run_start", info=_run_info(agent))
    result = {"tracer": tracer}
    start = time.time()
    try:
        yield result
    except BaseException as e:
        result["error"] = _error(e)
        raise
    finally:
        steps = [_step_summary(log) for log in agent.logs if type(log).__name__ == "ActionStep"]
        tracer.event(
            "run_end",
            answer=result.get("answer"),
            error=result.get("error"),
            n_steps=agent.step_number,
            steps=steps,
            elapsed_s=time.time() - start,
        )
