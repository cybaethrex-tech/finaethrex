"""The Anthropic client, run against canned HTTP responses: no network.

The SDK is real; only its transport is replaced, so these tests check the request the
SDK actually sends and how its responses and errors map onto the analyst's types.
"""

import json

import anthropic
import httpx2
import pytest

from finaethrex.analyst import LLMError, Mode, TransportError, build_request
from finaethrex.analyst.anthropic_client import AnthropicClient, classify
from tests.analyst.helpers import config, pack

CFG = config()
REQUEST = build_request(pack("xyz"), Mode.NEW, CFG)
FAKE_KEY = "test-key-not-a-real-key"
ANSWER = json.dumps(
    {
        "verdict": "buy",
        "confidence": 0.8,
        "thesis": "Margins are rising.",
        "invalidation": "Guidance is cut.",
        "key_risks": ["Execution"],
        "evidence_ids": ["n1"],
    }
)


def message(**changes) -> dict:
    data = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": ANSWER},
        ],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 120,
            "output_tokens": 340,
            "cache_creation_input_tokens": 3900,
            "cache_read_input_tokens": 0,
        },
    }
    data.update(changes)
    return data


class Server:
    """Records each request and answers from a list of (status, body or exception)."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        return httpx2.Response(status, json=body, headers={"request-id": "req_test_1"})


def client(server: Server) -> AnthropicClient:
    sdk = anthropic.Anthropic(
        api_key=FAKE_KEY,
        base_url="https://api.anthropic.test",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(server)),
        max_retries=0,
    )
    return AnthropicClient(CFG.model, client=sdk)


def error(status: int, kind: str = "api_error") -> tuple[int, dict]:
    return status, {"type": "error", "error": {"type": kind, "message": f"status {status}"}}


def test_the_request_sent_is_the_logged_body():
    server = Server((200, message()))
    client(server).complete(REQUEST)
    (sent,) = server.requests
    assert sent.url.path == "/v1/messages"
    assert json.loads(sent.content) == REQUEST.body
    assert sent.headers["anthropic-version"] == "2026-10-21"
    for key in ("temperature", "top_p", "top_k"):
        assert key not in json.loads(sent.content)


def test_the_response_maps_to_text_model_and_tokens():
    response = client(Server((200, message()))).complete(REQUEST)
    assert response.text == ANSWER  # the text blocks only: thinking is not the answer
    assert response.model == "claude-opus-5-5"
    assert response.stop_reason == "end_turn"
    assert response.request_id == "req_test_1"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (120, 340)
    assert response.usage.cache_creation_input_tokens == 3900
    assert response.usage.total == 120 + 340 + 3900
    assert json.loads(response.raw)["id"] == "msg_test"  # the full response, for the log


def test_several_text_blocks_are_joined():
    content = [{"type": "text", "text": ANSWER[:10]}, {"type": "text", "text": ANSWER[10:]}]
    assert client(Server((200, message(content=content)))).complete(REQUEST).text == ANSWER


def test_a_refusal_is_returned_not_raised():
    body = message(content=[], stop_reason="refusal")
    response = client(Server((200, body))).complete(REQUEST)
    assert (response.text, response.stop_reason) == ("", "refusal")


def test_missing_cache_counts_are_zero():
    usage = {"input_tokens": 5, "output_tokens": 6}
    response = client(Server((200, message(usage=usage)))).complete(REQUEST)
    assert response.usage.cache_read_input_tokens == 0
    assert response.usage.total == 11


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit_error"), (500, "api_error"), (503, "api_error"), (529, "overloaded_error")],
)
def test_transient_http_errors_are_transport_errors(status, kind):
    with pytest.raises(TransportError) as info:
        client(Server(error(status, kind))).complete(REQUEST)
    assert not info.value.timeout
    assert f"HTTP {status}" in str(info.value)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "invalid_request_error"),
        (401, "authentication_error"),
        (403, "permission_error"),
        (404, "not_found_error"),
        (501, "api_error"),
    ],
)
def test_other_http_errors_are_not_retried(status, kind):
    with pytest.raises(LLMError, match=f"HTTP {status}"):
        client(Server(error(status, kind))).complete(REQUEST)


def test_a_timeout_is_a_transport_error_marked_as_timeout():
    with pytest.raises(TransportError) as info:
        client(Server(httpx2.ReadTimeout("slow"))).complete(REQUEST)
    assert info.value.timeout


def test_a_dropped_connection_is_a_transport_error():
    with pytest.raises(TransportError) as info:
        client(Server(httpx2.ConnectError("refused"))).complete(REQUEST)
    assert not info.value.timeout


def test_the_sdk_does_not_retry_on_its_own(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    default = AnthropicClient(CFG.model)
    assert default._client.max_retries == 0
    assert default._client.timeout == 120.0
    server = Server(error(500))
    with pytest.raises(TransportError):
        client(server).complete(REQUEST)
    assert len(server.requests) == 1


def test_the_api_key_is_never_in_an_error_or_a_response():
    for reply in (error(401, "authentication_error"), httpx2.ConnectError("refused")):
        with pytest.raises((LLMError, TransportError)) as info:
            client(Server(reply)).complete(REQUEST)
        assert FAKE_KEY not in str(info.value)
    response = client(Server((200, message()))).complete(REQUEST)
    assert FAKE_KEY not in response.raw and FAKE_KEY not in REQUEST.text


def _status_error(cls, status: int):
    request = httpx2.Request("POST", "https://api.anthropic.test/v1/messages")
    return cls("x", response=httpx2.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    "cls",
    [anthropic.ContractSpendLimitReachedError, anthropic.EnforcedSpendLimitReachedError],
)
def test_a_spend_limit_is_not_retried_although_it_is_a_429(cls):
    assert issubclass(cls, anthropic.RateLimitError)
    assert isinstance(classify(_status_error(cls, 429)), LLMError)


def test_a_plain_rate_limit_is_retried():
    assert isinstance(classify(_status_error(anthropic.RateLimitError, 429)), TransportError)
