from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.ledger import LedgerConfigError, Rules, load_rules, rules_hash
from finaethrex.ledger.config import rules_from_mapping

ROOT = Path(__file__).resolve().parents[2]
GOOD = {"entry_window_sessions": 5, "max_holding_sessions": 63, "price_revision_pct": 1}


def test_the_committed_config_holds_the_approved_rules():
    rules = load_rules(ROOT / "config" / "ledger.toml")
    assert rules == Rules(5, 63, Decimal(1))


def test_missing_and_unknown_keys_are_refused():
    with pytest.raises(LedgerConfigError, match="missing keys: max_holding_sessions"):
        rules_from_mapping({k: v for k, v in GOOD.items() if k != "max_holding_sessions"})
    with pytest.raises(LedgerConfigError, match="unknown keys: spread"):
        rules_from_mapping({**GOOD, "spread": 1})


def test_bad_values_are_refused_as_config_errors():
    with pytest.raises(LedgerConfigError):
        rules_from_mapping({**GOOD, "entry_window_sessions": 0})
    with pytest.raises(LedgerConfigError):
        rules_from_mapping({**GOOD, "price_revision_pct": True})


def test_a_missing_or_broken_file_is_a_config_error(tmp_path):
    with pytest.raises(LedgerConfigError, match="not found"):
        load_rules(tmp_path / "none.toml")
    broken = tmp_path / "ledger.toml"
    broken.write_text("entry_window_sessions = ")
    with pytest.raises(LedgerConfigError, match="not valid TOML"):
        load_rules(broken)


def test_the_hash_follows_the_values_only():
    a = rules_from_mapping(GOOD)
    assert rules_hash(a) == rules_hash(rules_from_mapping(dict(reversed(GOOD.items()))))
    assert rules_hash(a) != rules_hash(rules_from_mapping({**GOOD, "entry_window_sessions": 1}))
    assert len(rules_hash(a)) == 64


def test_the_hash_does_not_depend_on_how_a_number_is_written():
    one = rules_from_mapping(GOOD)
    assert rules_hash(one) == rules_hash(Rules(5, 63, Decimal("1.00")))
    assert rules_hash(one) != rules_hash(Rules(5, 63, Decimal("1.5")))


def test_an_unreadable_file_is_a_config_error(tmp_path):
    with pytest.raises(LedgerConfigError):
        load_rules(tmp_path)  # a directory
    binary = tmp_path / "ledger.toml"
    binary.write_bytes(b"entry_window_sessions = 5\n\xff\xfe")
    with pytest.raises(LedgerConfigError):
        load_rules(binary)


def test_the_hash_does_not_depend_on_the_callers_decimal_context():
    import decimal

    rules = Rules(5, 63, Decimal("1.25"))
    expected = rules_hash(rules)
    with decimal.localcontext() as ctx:
        ctx.prec = 1
        assert rules_hash(rules) == expected
