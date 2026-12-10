"""Parsing of short duration text such as 30s, 1m, 2h and 1d."""

import re

SECONDS_PER_DURATION_UNIT = {
    "ms": 0.001,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}

DURATION_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)\s*$")


def parse_duration_seconds(duration_text: object) -> float:
    """Turn text like "1m" into seconds; plain numbers are taken as seconds."""
    if isinstance(duration_text, bool):
        raise ValueError(f"Not a duration: {duration_text!r}")
    if isinstance(duration_text, (int, float)):
        if duration_text < 0:
            raise ValueError(f"A duration cannot be negative: {duration_text!r}")
        return float(duration_text)
    if not isinstance(duration_text, str):
        raise ValueError(f"Not a duration: {duration_text!r}")
    duration_match = DURATION_PATTERN.match(duration_text)
    if duration_match is None:
        raise ValueError(
            f"Not a duration: {duration_text!r}. Use a number with a unit such as 30s, 1m, 2h or 1d."
        )
    amount, unit = duration_match.groups()
    return float(amount) * SECONDS_PER_DURATION_UNIT[unit]
