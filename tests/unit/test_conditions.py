import pytest

from app.services.conditions import ConditionError, evaluate, parse

V = {"amount": 1_000_000, "score": 700, "name": "bob", "ok": True, "bad": False, "nothing": None}


@pytest.mark.parametrize("expr,expected", [
    ("amount > 1000000", False),          # boundary: exactly 1,000,000 is NOT above
    ("amount <= 1000000", True),
    ("amount > 999999", True),
    ("amount >= 1000000", True),
    ("amount < 1000000", False),
    ("amount == 1000000", True),
    ("amount != 1000000", False),
    ("score >= 600 and amount <= 1000000", True),
    ("score < 600 or amount > 5", True),
    ("not ok", False),
    ("not not ok", True),
    ("ok and not bad", True),
    ("name == 'bob'", True),
    ('name == "alice"', False),
    ("name < 'carl'", True),
    ("ok == true", True),
    ("bad == false", True),
    ("(score < 600 or score > 650) and ok", True),
    ("score > -1", True),
    ("amount > 1.5", True),
    ("nothing == nothing", True),
    ("ok", True),
    ("bad", False),
    # precedence: and binds tighter than or
    ("true or false and false", True),
    ("(true or false) and false", False),
    # a bool is never equal to a number
    ("ok == 1", False),
])
def test_evaluate(expr, expected):
    assert evaluate(expr, V) is expected


def test_short_circuit_skips_unknown_variable():
    assert evaluate("true or missing > 1", {}) is True
    assert evaluate("false and missing > 1", {}) is False


@pytest.mark.parametrize("bad", [
    "", "   ", "amount >", "> 5", "amount > > 5", "(amount > 5", "amount > 5)", "amount 5",
    "amount = 5", "amount && ok", "a > 1 b", "'unterminated", "amount > 5 or", "not", "- x", "1 + 2",
    "__import__('os')", "amount.real", "f(1)", "a < b < c",
])
def test_parse_rejects_bad_syntax(bad):
    with pytest.raises(ConditionError):
        parse(bad)


def test_unknown_variable():
    with pytest.raises(ConditionError, match="unknown variable 'missing'"):
        evaluate("missing > 1", {})


@pytest.mark.parametrize("expr", ["name > 5", "amount < 'x'", "ok > 0", "nothing > 1"])
def test_incomparable_types(expr):
    with pytest.raises(ConditionError, match="cannot compare"):
        evaluate(expr, V)


def test_no_python_evaluation():
    # Would be dangerous under eval(); here it is simply a syntax error.
    with pytest.raises(ConditionError):
        evaluate("__import__('os').system('true')", V)
