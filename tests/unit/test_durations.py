import pytest

from app.services.durations import parse_duration


@pytest.mark.parametrize("text,seconds", [("5s", 5), ("30m", 1800), ("24h", 86400), ("1s", 1), ("120s", 120)])
def test_valid(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("bad", ["", "24", "h", "1d", "1.5h", "-5s", "5 s", " 5s", "5S", "0s", "0h", "5sx", None, 5])
def test_invalid(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)
