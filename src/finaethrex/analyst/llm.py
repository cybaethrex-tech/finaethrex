"""The LLM boundary: a request goes in, text comes out, with the model name and tokens.

The analyst depends only on :class:`LLMClient`. The Anthropic implementation lives in
``anthropic_client``; tests use a fake that replays saved responses.

A client raises :class:`TransportError` for failures worth one more try (a timeout,
a dropped connection, rate limiting, an overloaded server) and :class:`LLMError` for
everything else. The analyst retries only transport errors, never an answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from finaethrex.analyst.models import Usage


@dataclass(frozen=True)
class Request:
    """The exact request body, its canonical text (what is logged) and its SHA-256."""

    body: dict[str, Any]
    text: str
    sha256: str


@dataclass(frozen=True)
class LLMResponse:
    text: str  # the answer: the text blocks, joined
    model: str  # the model that answered, as the API reports it
    usage: Usage
    stop_reason: str | None
    request_id: str | None
    raw: str  # the full response as JSON, for the log


class TransportError(Exception):
    """The call did not complete for a reason that may pass: retry it (bounded)."""

    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout


class LLMError(Exception):
    """The call failed and retrying will not help (a bad request, auth, a spend limit)."""


class LLMClient(Protocol):
    def complete(self, request: Request) -> LLMResponse: ...
