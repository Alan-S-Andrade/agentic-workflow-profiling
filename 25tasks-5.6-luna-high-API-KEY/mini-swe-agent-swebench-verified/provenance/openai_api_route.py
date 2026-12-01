"""Route for BACKEND=openai-api: the same LiteLLM client and the same requests as the chatgpt/ (subscription) route, but
to api.openai.com with the API key. The run scripts put this directory on PYTHONPATH, so Python loads this file first and
it wraps litellm.completion below the collectors' own wrappers (client-side stop, tracing). For openai/responses/ models
it does what LiteLLM's chatgpt/ provider does to a request:
- the system message becomes `instructions`, after $CHATGPT_DEFAULT_INSTRUCTIONS unless it contains that text;
- store=False, include=["reasoning.encrypted_content"], no parallel_tool_calls;
- the session id, which chatgpt/ sends as a header for the prompt cache, becomes `prompt_cache_key`.
Remaining differences: host, credentials and client headers, and that mini-SWE-agent's calls aren't streamed (chatgpt/
always streams; DABstep's are streamed on both routes).
The key (OPEN_API_KEY in ~/.env) is read here and passed to LiteLLM directly. It is never put in the environment, where
the DABstep agent's code could read it, and the tracing above never sees it."""
import os
import re
from pathlib import Path

import litellm

_text = Path(os.environ.get("OPENAI_API_ENV_FILE", Path.home() / ".env")).read_text()
_key = re.search(r"^\s*OPEN(?:AI)?_API_KEY\s*=\s*['\"]?([^'\"\s]+)", _text, re.M).group(1)
del _text
_completion = litellm.completion


def _content_text(content):
    return content if isinstance(content, str) else "".join(part.get("text", "") for part in content)


def completion(*args, **kwargs):
    if not kwargs.get("model", "").startswith("openai/responses/"):
        return _completion(*args, **kwargs)
    messages = list(kwargs["messages"])
    base, system = os.environ.get("CHATGPT_DEFAULT_INSTRUCTIONS", ""), ""
    if messages and messages[0]["role"] == "system":
        system = _content_text(messages.pop(0)["content"])
    instructions = system if base in system else f"{base}\n\n{system}" if system else base
    kwargs = {k: v for k, v in kwargs.items() if k not in ("parallel_tool_calls", "api_key")}
    kwargs |= {"messages": messages, "instructions": instructions, "store": False, "include": ["reasoning.encrypted_content"],
               "api_key": _key, "api_base": os.environ.get("OPENAI_API_ROUTE_BASE") or None}  # the base only for local tests
    if kwargs.get("litellm_session_id"):
        kwargs["prompt_cache_key"] = kwargs["litellm_session_id"]
    return _completion(*args, **kwargs)


litellm.completion = completion
