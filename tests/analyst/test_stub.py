"""The stub client: fixed answers from a file, always named "stub"."""

import json

import pytest

from finaethrex.analyst import Mode, build_request
from finaethrex.analyst.models import Usage
from finaethrex.analyst.stub import STUB_MODEL, StubClient, StubError, stub_config
from tests.analyst.helpers import config as make_config
from tests.analyst.helpers import pack as load_pack

ANSWER = {
    "verdict": "buy",
    "confidence": 0.7,
    "thesis": "Stub.",
    "invalidation": "Stub.",
    "key_risks": ["Stub."],
    "evidence_ids": ["n1"],
}


@pytest.fixture
def config():
    return make_config()


def test_returns_the_answer_for_the_symbol_and_mode(config):
    pack = load_pack("xyz")
    client = StubClient({pack.symbol: {"new": ANSWER}})
    response = client.complete(build_request(pack, Mode.NEW, config))
    assert json.loads(response.text) == ANSWER
    assert response.model == STUB_MODEL
    assert response.usage == Usage()
    assert response.stop_reason == "end_turn"


def test_no_answer_for_the_mode_gives_an_empty_response(config):
    pack = load_pack("xyz")
    client = StubClient({pack.symbol: {"new": ANSWER}})
    assert client.complete(build_request(pack, Mode.REVIEW, config)).text == ""
    assert StubClient({}).complete(build_request(pack, Mode.NEW, config)).text == ""


def test_stub_config_names_the_model_stub(config):
    assert stub_config(config).model.name == STUB_MODEL
    assert stub_config(config).model.max_tokens == config.model.max_tokens


def test_unknown_mode_in_the_file_is_rejected():
    with pytest.raises(StubError, match="unknown modes"):
        StubClient({"XYZ": {"sell": ANSWER}})


def test_missing_or_bad_file(tmp_path):
    with pytest.raises(StubError, match="needs this verdict file"):
        StubClient.from_file(tmp_path / "missing.json")
    (tmp_path / "bad.json").write_text("[1")
    with pytest.raises(StubError, match="not valid JSON"):
        StubClient.from_file(tmp_path / "bad.json")
