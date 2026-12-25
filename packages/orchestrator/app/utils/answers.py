"""
Values in an AI's JSON answer, in the type the rest of Pulse expects.

Models sometimes write null, "42-45" as a line or "high" as a confidence.
Refusing such a value lost the whole finding, without a word to the user.
"""

from __future__ import annotations

import json
import re
from typing import Any

_WORDS = {"certain": 0.95, "very high": 0.95, "high": 0.9, "medium": 0.7, "moderate": 0.7, "low": 0.4}


def as_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return "\n".join(value)
    return json.dumps(value, ensure_ascii=False)


def as_line(value: Any) -> int:
    """The first line number in it, or 0: "42-45" and "L42" are line 42."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    number = re.search(r"\d+", value) if isinstance(value, str) else None
    return int(number[0]) if number else 0


def as_confidence(value: Any, default: float) -> float:
    """0 to 1. Understands "high", "85%" and 85."""
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _WORDS:
            return _WORDS[word]
        value = word.rstrip("% ")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(0.0, min(1.0, number / 100 if number > 1 else number))
