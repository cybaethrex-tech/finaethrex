"""A deterministic stand-in for the LLM, for trying the pipeline without an API key.

STUB OUTPUT IS NOT REAL AI OUTPUT. The stub reads a verdict for each symbol from a file
and returns it, word for word, for both calls. It never looks at the evidence. Every
row it produces records the model name "stub", the run is recorded as a stub run, and
the dashboard shows a "STUB ANALYST: not real AI output" banner on that run's pages.

The file maps each symbol to its answer per mode::

    {"QVRN": {"new": {"verdict": "buy", "confidence": 0.72, "thesis": "...",
                      "invalidation": "...", "key_risks": ["..."],
                      "evidence_ids": ["QVRN-n1"]}}}

The answer goes through the analyst's real parser, so it must be valid there (allowed
verdict for the mode, evidence ids that are in the pack). A symbol or mode with no
answer gets an empty response, and the analyst fails closed: no buy, and a held
position goes to a human.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from finaethrex.analyst.config import AnalystConfig
from finaethrex.analyst.llm import LLMResponse, Request
from finaethrex.analyst.models import Mode, Usage

STUB_MODEL = "stub"
STUB_FILE = "stub_verdicts.json"
_HEADER = re.compile(r'Mode: "(new|review)"\. Symbol: (.+?)\. Market: ')


class StubError(ValueError):
    """The stub verdict file is missing or malformed."""


def stub_config(config: AnalystConfig) -> AnalystConfig:
    """The analyst config with the model named "stub", so every row the analyst writes
    from its config (outcomes, the run totals) says so too."""
    return replace(config, model=replace(config.model, name=STUB_MODEL))


class StubClient:
    def __init__(self, verdicts: Mapping[str, Mapping[str, Any]]) -> None:
        for symbol, by_mode in verdicts.items():
            if not isinstance(symbol, str) or not isinstance(by_mode, Mapping):
                raise StubError(f"{symbol!r}: expected an object of mode to answer")
            unknown = set(by_mode) - {m.value for m in Mode}
            if unknown:
                raise StubError(f"{symbol}: unknown modes {sorted(unknown)}")
        self.verdicts = verdicts

    @classmethod
    def from_file(cls, path: str | Path) -> StubClient:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise StubError(f"{path}: the stub analyst needs this verdict file") from exc
        except json.JSONDecodeError as exc:
            raise StubError(f"{path}: not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise StubError(f"{path}: expected an object of symbol to answers")
        return cls(data)

    def complete(self, request: Request) -> LLMResponse:
        content = request.body["messages"][0]["content"]
        match = _HEADER.match(content)
        if match is None:
            raise StubError("the request does not start with the analyst's mode and symbol")
        mode, symbol = match.group(1), html.unescape(match.group(2))
        answer = self.verdicts.get(symbol, {}).get(mode)
        text = "" if answer is None else json.dumps(answer, sort_keys=True)
        return LLMResponse(
            text=text,
            model=STUB_MODEL,
            usage=Usage(),
            stop_reason="end_turn",
            request_id=None,
            raw=json.dumps({"stub": True, "text": text}, sort_keys=True),
        )
