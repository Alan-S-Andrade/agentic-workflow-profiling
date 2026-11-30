import time
from contextlib import nullcontext
from typing import Optional

from smolagents import LiteLLMModel
from tenacity import retry, stop_after_attempt, before_sleep_log, retry_if_exception_type, wait_exponential, wait_random
import litellm
from litellm.types.utils import Usage
import logging

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)


def _provider_applies_stop(model: str) -> bool:
    try:
        model_name, provider, *_ = litellm.get_llm_provider(model)
        return "stop" in (litellm.get_supported_openai_params(model=model_name, custom_llm_provider=provider) or [])
    except Exception:
        return True  # unknown provider: send `stop` as usual


_completion = litellm.completion


def completion_with_client_stop(*args, **kwargs):
    """litellm.completion, except when the provider can't apply `stop` (e.g. chatgpt/, which then keeps generating
    past `<end_code>`, inventing observations and further steps, until it hits max_tokens): then stream the reply and
    close the stream as soon as a stop sequence appears, as an API that supports `stop` would stop there.

    The backend reports usage only at the end of a stream, so for a reply closed early, usage is LiteLLM's local count
    of the prompt and of the received text, without reasoning or cached tokens; `_hidden_params["client_stop"]`
    says whether that happened."""
    stop = kwargs.get("stop")
    if not stop or kwargs.get("stream") or _provider_applies_stop(kwargs.get("model", "")):
        return _completion(*args, **kwargs)
    stop = [stop] if isinstance(stop, str) else list(stop)
    kwargs = {k: v for k, v in kwargs.items() if k != "stop"}
    start = time.time()
    stream = _completion(*args, stream=True, stream_options={"include_usage": True}, **kwargs)
    # For Responses-API providers (chatgpt/) the response headers (e.g. ChatGPT usage %) sit on the inner iterator
    inner = getattr(getattr(stream, "completion_stream", None), "streaming_response", None)
    headers = {**((getattr(inner, "_hidden_params", None) or {}).get("additional_headers") or {}),
               **((stream._hidden_params or {}).get("additional_headers") or {})}
    chunks, text, first_token_at, stopped_at, backend_usage = [], "", None, None, None
    try:
        for chunk in stream:
            chunks.append(chunk)
            if getattr(chunk, "usage", None):
                backend_usage = chunk.usage
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                first_token_at = first_token_at or time.time()
                scan_from = max(0, len(text) - max(map(len, stop)) + 1)  # a stop sequence may span chunks
                text += delta
                if any(s in text[scan_from:] for s in stop):
                    stopped_at = time.time()
                    break
    finally:
        stream.close()
    end = time.time()
    response = litellm.stream_chunk_builder(chunks, messages=kwargs.get("messages"))
    if backend_usage is not None:
        response.usage = backend_usage
    else:  # local estimate; leave reasoning/cached tokens unknown rather than 0
        response.usage = Usage(prompt_tokens=response.usage.prompt_tokens,
                               completion_tokens=response.usage.completion_tokens,
                               total_tokens=response.usage.total_tokens)
    if stopped_at is not None:
        response.choices[0].finish_reason = "stop"
    response._hidden_params = {
        **(response._hidden_params or {}),
        **(stream._hidden_params or {}),
        "additional_headers": headers,
        "_response_ms": (end - start) * 1000,
        "client_stop": {
            "closed_at_stop_sequence": stopped_at is not None,
            "time_to_first_token_s": first_token_at and first_token_at - start,
            "time_to_stop_s": stopped_at and stopped_at - start,
            "usage_from_backend": backend_usage is not None,
        },
    }
    return response


litellm.completion = completion_with_client_stop  # smolagents looks it up on the module at call time


def with_broken_end_code_stop(stop_sequences):
    """The model sometimes writes "<end_code" without the ">" and keeps going (more invented steps, whose code blocks
    smolagents would run together). "<end_code>" starts with "<end_code", so also stopping there ends normal replies at
    the same place and catches the broken marker too."""
    if stop_sequences and "<end_code>" in stop_sequences and "<end_code" not in stop_sequences:
        return [*stop_sequences, "<end_code"]
    return stop_sequences


class LiteLLMModelWithBackOff(LiteLLMModel):
    def __init__(self, max_tokens: Optional[int] = 1500, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_tokens = max_tokens

    @retry(
        stop=stop_after_attempt(450),
        wait=wait_exponential(min=1, max=120, exp_base=2, multiplier=1) + wait_random(0, 5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        retry=retry_if_exception_type((
                litellm.Timeout,
                litellm.RateLimitError,
                litellm.APIConnectionError,
                litellm.InternalServerError
        ))
    )
    def __call__(self, *args, **kwargs):
        tracer = getattr(self, "tracer", None)  # set by tracing.trace_task
        if "stop_sequences" in kwargs:
            kwargs["stop_sequences"] = with_broken_end_code_stop(kwargs["stop_sequences"])
        elif len(args) > 1:
            args = (args[0], with_broken_end_code_stop(args[1]), *args[2:])
        with tracer.llm_call() if tracer else nullcontext({}) as record:
            message = super().__call__(max_tokens=self.max_tokens, *args, **kwargs)
            # Cut at the first stop sequence, as an API that supports `stop` would have: a reply streamed by
            # completion_with_client_stop ends within the chunk holding the stop sequence; a no-op when `stop` was
            # applied by the provider.
            stop_sequences = kwargs.get("stop_sequences") or (args[1] if len(args) > 1 else None)
            cut = None
            if stop_sequences and message.content:
                cut = min((i for s in stop_sequences if (i := message.content.find(s)) >= 0), default=None)
                if cut is not None:
                    message.content = message.content[:cut]
            record |= {"agent_content": message.content, "stop_cut": cut is not None}
        return message
