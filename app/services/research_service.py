"""Company research note: fetch fundamentals and sector peers, run the rules engine, cache the result."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from app.analytics import research
from app.data import peers as peer_lists
from app.providers.yahoo_fundamentals import FundamentalsError, SymbolNotFound, YahooFundamentals

__all__ = ["FundamentalsError", "SymbolNotFound", "get_note", "narration_facts"]

_yf = YahooFundamentals()
_pool = ThreadPoolExecutor(max_workers=6)
_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}
NOTE_TTL = 6 * 3600
PEER_TTL = 12 * 3600
MAX_PEERS = 8


def _cached(key: str, ttl: float, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        if len(_cache) > 800:
            _cache.clear()
        _cache[key] = (now, val)
    return val


def _peers(symbol: str, sector: str | None, industry: str | None) -> list[dict]:
    cands = peer_lists.candidates(symbol, sector)[:14]
    got = [p for p in _pool.map(lambda s: _cached(f"peer:{s}", PEER_TTL, lambda: _yf.peer_stats(s)), cands) if p]
    same = [p for p in got if industry and p["profile"].get("industry") == industry]
    return (same if len(same) >= 3 else got)[:MAX_PEERS]


def get_note(symbol: str) -> dict:
    def load():
        company = _yf.company(symbol)
        prof = company["profile"]
        note = research.build(company, _peers(symbol, prof.get("sector"), prof.get("industry")))
        note["generated_at"] = int(time.time())
        return note

    return _cached(f"note:{symbol}", NOTE_TTL, load)


def narration_facts(note: dict) -> dict:
    return research.facts(note)
