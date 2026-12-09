"""Guard against invented figures: every number in generated text must appear in the facts it was given."""

import json
import re

_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_ALWAYS_OK = {100.0}  # "out of 100"


def _numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def unverified_numbers(text: str, facts: dict) -> list[str]:
    """Numbers in `text` with no counterpart (within 0.1% or 0.05, i.e. rounding) among the numbers in `facts`. Years are ignored."""
    allowed = set(_numbers(json.dumps(facts, default=str)))
    bad = []
    for raw in _NUM.findall(text):
        v = float(raw.replace(",", ""))
        if v in _ALWAYS_OK or 1900 <= v <= 2100:
            continue
        if any(abs(abs(v) - abs(a)) <= max(0.051, abs(a) * 0.001) for a in allowed):
            continue
        bad.append(raw)
    return list(dict.fromkeys(bad))
