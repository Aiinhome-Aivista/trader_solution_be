"""Helpers shared by the capability modules: sanitising untrusted text, timestamps, staleness warnings, symbol checks."""
import re
from datetime import UTC, datetime

from fastapi import HTTPException

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁦-⁩]")  # control + bidi/zero-width characters
_SYM = re.compile(r"^[A-Za-z0-9.\-^=]{1,15}$")


def clean_text(v: str | None, limit: int = 600) -> str | None:
    """Untrusted text (articles, user prose) is stripped of control/bidi characters and capped before it reaches a prompt."""
    if v is None:
        return None
    return _CTRL.sub(" ", v).replace("\r", " ").strip()[:limit]


def valid_symbol(raw: str) -> str:
    s = raw.strip()
    if not _SYM.match(s):
        raise HTTPException(422, "Invalid symbol")
    return s.upper()


def iso(ts: int | float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_warning(ts: int | float | None, max_age_s: int, label: str) -> str | None:
    if not ts:
        return f"{label}: no timestamp available, freshness cannot be confirmed."
    age = datetime.now(UTC).timestamp() - ts
    if age > max_age_s:
        hours = age / 3600
        return f"{label} is {hours / 24:.1f} days old." if hours >= 48 else f"{label} is {hours:.0f} hours old."
    return None


def prune(d: dict) -> dict:
    """Drop null/empty values so the model never sees (or is tempted to fill) blanks."""
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}
