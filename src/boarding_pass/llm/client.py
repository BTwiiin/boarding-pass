"""One chat call to an OpenAI-compatible server, streamed and measured.

`LLMClient.chat(messages)` returns a `CallRecord`: the request as sent, the full text, the reasoning
(when the server returns it separately or as a <think> block), the answer the grader sees, token
counts (null when the server sends no usage: never estimated), time to first token, latency and
timestamps. Connection errors, timeouts, HTTP 5xx and streams that break off without a finish_reason
(e.g. the server ran out of memory) are retried 3 times with backoff; after that, or on any other HTTP
error, the record carries `infra_error` instead of a reply. An infra error is not
a model failure: the metrics leave it out.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import openai
from pydantic import BaseModel, Field

from boarding_pass.config import OPENAI_SAMPLING_KEYS, ModelConfig

NO_KEY = "not-needed"  # local servers ignore the key, but the client wants one
DEFAULT_BACKOFF_S = (2.0, 4.0, 8.0)  # waits before retry 1, 2, 3

_THINK_RE = re.compile(r"^\s*<think>(.*?)</think>\s*", re.DOTALL)


class IncompleteStream(Exception):
    """The stream ended without a finish_reason: the server broke off, the model did not finish."""


class CallRecord(BaseModel):
    request: dict[str, Any]
    content: str | None = None  # the full streamed text
    answer: str | None = None  # content without a leading <think> block: what the grader sees
    reasoning: str | None = None
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    ttft_s: float | None = None  # time to the first streamed token (reasoning or content)
    latency_s: float | None = None
    started_at: str
    ended_at: str
    attempts: int = 1
    attempt_errors: list[str] = Field(default_factory=list)  # errors of the attempts that failed
    infra_error: str | None = None


def split_reasoning(content: str) -> tuple[str, str | None]:
    """(answer, reasoning) from the content. A leading <think>...</think> block is reasoning. Some chat
    templates put the opening <think> into the prompt, so the reply starts inside the block: text
    before a </think> with no <think> before it is reasoning too. A <think> that is never closed (a
    cut-off reply) leaves no answer."""
    m = _THINK_RE.match(content)
    if m:
        return content[m.end():], m.group(1).strip()
    stripped = content.lstrip()
    if stripped.startswith("<think>"):
        return "", stripped[len("<think>"):].strip()
    if "</think>" in content:
        before, _, after = content.partition("</think>")
        return after.lstrip(), before.strip()
    return content, None


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _retryable(err: Exception) -> bool:
    if isinstance(err, (openai.APIConnectionError, IncompleteStream)):  # the first includes APITimeoutError
        return True
    return isinstance(err, openai.APIStatusError) and err.status_code >= 500


def _describe(err: Exception) -> str:
    if isinstance(err, openai.APIStatusError):
        return f"HTTP {err.status_code}: {err.message}"
    return f"{type(err).__name__}: {err}"


class LLMClient:
    def __init__(self, model: ModelConfig, *, backoff_s: Sequence[float] = DEFAULT_BACKOFF_S,
                 sleep: Callable[[float], None] = time.sleep):
        self.model = model
        self.backoff_s = tuple(backoff_s)
        self.sleep = sleep
        key = os.environ.get(model.api_key_env, "") if model.api_key_env else NO_KEY
        if model.api_key_env and not key:
            raise RuntimeError(f"environment variable {model.api_key_env} is not set")
        # max_retries=0: retries are ours, so every attempt is counted and logged
        self.client = openai.OpenAI(base_url=model.base_url, api_key=key, max_retries=0,
                                    timeout=model.request_timeout_s)

    def request_params(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Every parameter sent: OpenAI sampling keys as arguments, the others in extra_body."""
        sampling = {k: v for k, v in self.model.sampling.model_dump().items() if v is not None}
        params: dict[str, Any] = {"model": self.model.model, "messages": messages,
                                  "max_tokens": self.model.max_tokens, "stream": True}
        if self.model.stream_usage:
            params["stream_options"] = {"include_usage": True}
        params.update({k: v for k, v in sampling.items() if k in OPENAI_SAMPLING_KEYS})
        extra = {k: v for k, v in sampling.items() if k not in OPENAI_SAMPLING_KEYS}
        extra.update(self.model.extra_body)
        if extra:
            params["extra_body"] = extra
        params["timeout"] = self.model.request_timeout_s
        return params

    def list_models(self) -> dict[str, Any] | None:
        """The server's /models answer, or None if it has none."""
        try:
            return self.client.models.list().model_dump(mode="json")
        except openai.OpenAIError:
            return None

    def _stream(self, params: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        ttft = None
        content: list[str] = []
        reasoning: list[str] = []
        finish = usage = None
        stream = self.client.chat.completions.create(**params)
        with stream:
            for chunk in stream:
                if chunk.usage is not None:
                    usage = chunk.usage
                for choice in chunk.choices[:1]:
                    delta = choice.delta
                    extra = delta.model_extra or {}
                    piece_r = extra.get("reasoning_content") or extra.get("reasoning")
                    if delta.content:
                        content.append(delta.content)
                    if isinstance(piece_r, str) and piece_r:
                        reasoning.append(piece_r)
                    if ttft is None and (delta.content or piece_r):
                        ttft = time.perf_counter() - t0
                    if choice.finish_reason:
                        finish = choice.finish_reason
        if finish is None:
            raise IncompleteStream("the stream ended without a finish_reason")
        details = getattr(usage, "completion_tokens_details", None) if usage else None
        return {
            "content": "".join(content), "reasoning_field": "".join(reasoning) or None, "finish_reason": finish,
            "prompt_tokens": usage.prompt_tokens if usage else None,
            "completion_tokens": usage.completion_tokens if usage else None,
            "reasoning_tokens": getattr(details, "reasoning_tokens", None) if details else None,
            "ttft_s": ttft, "latency_s": time.perf_counter() - t0,
        }

    def chat(self, messages: list[dict[str, str]]) -> CallRecord:
        params = self.request_params(messages)
        logged = {k: v for k, v in params.items()}
        started = _now()
        errors: list[str] = []
        for attempt in range(len(self.backoff_s) + 1):
            if attempt:
                self.sleep(self.backoff_s[attempt - 1])
            try:
                out = self._stream(params)
            except (openai.OpenAIError, IncompleteStream) as err:
                errors.append(_describe(err))
                if _retryable(err) and attempt < len(self.backoff_s):
                    continue
                return CallRecord(request=logged, started_at=started, ended_at=_now(), attempts=attempt + 1,
                                  attempt_errors=errors, infra_error=errors[-1])
            answer, think = split_reasoning(out["content"])
            reasoning = out.pop("reasoning_field") or think
            return CallRecord(request=logged, answer=answer, reasoning=reasoning, started_at=started,
                              ended_at=_now(), attempts=attempt + 1, attempt_errors=errors, **out)
        raise AssertionError("unreachable")
