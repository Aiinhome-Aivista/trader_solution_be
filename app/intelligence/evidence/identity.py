"""Collision-free deterministic evidence ID generation (Stage 2B.2)."""
import urllib.parse
import uuid
from datetime import UTC, datetime


def _escape_segment(raw: str | None, fallback: str = "unknown") -> str:
    cleaned = (raw or "").strip() or fallback
    return urllib.parse.quote(cleaned, safe="._~-")


def _normalize_timestamp_anchor(ts: str | int | float) -> str:
    """Preserve sub-second precision when present to prevent same-second collisions."""
    if isinstance(ts, (int, float)):
        if isinstance(ts, float) and not ts.is_integer():
            us = int(round(ts * 1_000_000))
            return f"ts_{us // 1_000_000}_{us % 1_000_000:06d}"
        return f"ts_{int(ts)}"
    raw = ts.strip()
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Timezone-naive ISO-8601 timestamp is not permitted; supply explicit offset or 'Z'.")
    epoch = dt.astimezone(UTC).timestamp()
    sec = int(epoch)
    usec = dt.microsecond
    return f"ts_{sec}_{usec:06d}" if usec else f"ts_{sec}"


def build_evidence_id(
    category: str,
    subject: str,
    metric: str,
    source: str | None,
    timeframe: str | None,
    *,
    observation_timestamp: str | int | float | None = None,
    snapshot_id: str | None = None,
) -> tuple[str, bool, list[str]]:
    """Build a canonical, delimiter-safe evidence_id.

    Returns (evidence_id, identity_reusable, diagnostics).
    """
    diags: list[str] = []
    if observation_timestamp is not None and str(observation_timestamp).strip():
        try:
            anchor = _normalize_timestamp_anchor(observation_timestamp)
            reusable = True
        except ValueError:
            anchor = f"ephemeral_{uuid.uuid4().hex}"
            reusable = False
            diags.append(
                f"identity_non_reusable: invalid observation_timestamp '{observation_timestamp}' "
                f"for {category}/{subject}/{metric}."
            )
    elif snapshot_id and snapshot_id.strip():
        anchor = f"snap_{_escape_segment(snapshot_id)}"
        reusable = True
    else:
        anchor = f"ephemeral_{uuid.uuid4().hex}"
        reusable = False
        diags.append(
            f"identity_non_reusable: missing both observation_timestamp and snapshot_id for {category}/{subject}/{metric}."
        )

    parts = [
        _escape_segment(category.lower()),
        _escape_segment(subject),
        _escape_segment(metric.lower()),
        _escape_segment((source or "unknown").lower()),
        _escape_segment((timeframe or "unspecified").lower()),
        anchor,
    ]
    return ":".join(parts), reusable, diags
