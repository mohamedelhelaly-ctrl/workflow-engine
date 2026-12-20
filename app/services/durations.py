"""Parse duration strings such as "24h", "30m", "5s" into whole seconds."""
import re

_PATTERN = re.compile(r"(\d+)([smh])")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}


def parse_duration(text: str) -> int:
    """Return seconds. Raises ValueError on anything but <positive int><s|m|h>."""
    if not isinstance(text, str):
        raise ValueError(f"duration must be a string like '24h', got {text!r}")
    m = _PATTERN.fullmatch(text)
    if m is None:
        raise ValueError(f"invalid duration {text!r}: expected <number><s|m|h>, e.g. '24h', '30m', '5s'")
    seconds = int(m.group(1)) * _UNIT_SECONDS[m.group(2)]
    if seconds <= 0:
        raise ValueError(f"invalid duration {text!r}: must be greater than zero")
    return seconds
