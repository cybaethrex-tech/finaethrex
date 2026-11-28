"""The Anthropic implementation of :class:`LLMClient`, on the official Python SDK.

Credentials come from the environment (``ANTHROPIC_API_KEY``, or whatever else the SDK
resolves). This module never reads, logs or stores them.

Structured output uses ``output_config.format`` with a JSON schema, as Anthropic's
documentation recommends. Thinking is left at the model's default (adaptive on Claude
Opus 5.5) and steered with ``output_config.effort``. No sampling parameters are sent:
current models reject them.

Server-side refusal fallbacks are deliberately not enabled: they would let a different
model answer silently. A refusal is a failed call, and the analyst fails closed.

The SDK's own retries are off (``max_retries=0``): the analyst retries transport errors
itself, a bounded number of times, and logs every attempt.
"""

from __future__ import annotations

from typing import Any

import anthropic

from finaethrex.analyst.config import ModelConfig
from finaethrex.analyst.llm import LLMError, LLMResponse, Request, TransportError
from finaethrex.analyst.models import Usage

# 429s that are about money, not rate: retrying will not help.
SPEND_LIMIT_ERRORS = (
    anthropic.ContractSpendLimitReachedError,
    anthropic.EnforcedSpendLimitReachedError,
)


def _describe(exc: anthropic.APIError) -> str:
    status = getattr(exc, "status_code", None)
    prefix = f"HTTP {status}: " if status is not None else ""
    return f"{type(exc).__name__}: {prefix}{exc.message}"


def classify(exc: anthropic.APIError) -> TransportError | LLMError:
    """Map an SDK error to a transport error (retry) or an LLM error (do not retry)."""
    if isinstance(exc, anthropic.APITimeoutError):
        return TransportError(_describe(exc), timeout=True)
    if isinstance(exc, anthropic.APIConnectionError):
        return TransportError(_describe(exc))
    if isinstance(exc, SPEND_LIMIT_ERRORS):
        return LLMError(_describe(exc))
    if isinstance(exc, (anthropic.RateLimitError, anthropic.RequestTimeoutError)):
        return TransportError(_describe(exc))
    if isinstance(exc, anthropic.HTTPNotImplementedError):
        return LLMError(_describe(exc))
    if isinstance(exc, anthropic.InternalServerError):  # 500, 502, 503, 504, 529
        return TransportError(_describe(exc))
    return LLMError(_describe(exc))


class AnthropicClient:
    def __init__(self, config: ModelConfig, *, client: anthropic.Anthropic | None = None):
        self._client = client or anthropic.Anthropic(
            timeout=float(config.timeout_seconds), max_retries=0
        )

    def complete(self, request: Request) -> LLMResponse:
        try:
            message = self._client.messages.create(**request.body)
        except anthropic.APIError as exc:
            raise classify(exc) from exc
        return to_response(message)


def to_response(message: Any) -> LLMResponse:
    usage = message.usage
    return LLMResponse(
        text="".join(block.text for block in message.content if block.type == "text"),
        model=message.model,
        usage=Usage(
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
            cache_read_input_tokens=usage.cache_read_input_tokens or 0,
        ),
        stop_reason=message.stop_reason,
        request_id=getattr(message, "_request_id", None),
        raw=message.to_json(indent=None),
    )
