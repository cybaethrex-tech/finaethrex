import itertools

from finaethrex.screener.ranking import percentiles


def test_simple_ranks():
    keys = {"A": 1.0, "B": 3.0, "C": 2.0}
    assert percentiles(keys, higher_is_better=True) == {"A": 0.0, "C": 0.5, "B": 1.0}
    assert percentiles(keys, higher_is_better=False) == {"A": 1.0, "C": 0.5, "B": 0.0}


def test_ties_share_the_average_rank():
    keys = {"A": 1, "B": 2, "C": 2, "D": 3}
    # ranks: A 1, B and C 2.5, D 4 -> (rank - 1) / 3
    assert percentiles(keys, higher_is_better=True) == {"A": 0.0, "B": 0.5, "C": 0.5, "D": 1.0}
    assert percentiles(keys, higher_is_better=False) == {"A": 1.0, "B": 0.5, "C": 0.5, "D": 0.0}


def test_all_equal_is_the_middle():
    assert percentiles(dict.fromkeys("ABC", 7), higher_is_better=True) == dict.fromkeys("ABC", 0.5)


def test_one_and_none():
    assert percentiles({"A": 5}, higher_is_better=False) == {"A": 1.0}
    assert percentiles({}, higher_is_better=True) == {}


def test_tuple_keys_order_lexicographically():
    keys = {"A": (2, -0.5), "B": (1, 0.9), "C": (2, 0.1), "D": (0, 5.0)}
    assert percentiles(keys, higher_is_better=True) == {
        "D": 0.0,
        "B": 1 / 3,
        "A": 2 / 3,
        "C": 1.0,
    }


def test_input_order_never_matters():
    keys = {"A": 3, "B": 1, "C": 3, "D": 2, "E": 1}
    expected = percentiles(keys, higher_is_better=True)
    for order in itertools.permutations(keys):
        shuffled = {k: keys[k] for k in order}
        assert percentiles(shuffled, higher_is_better=True) == expected
