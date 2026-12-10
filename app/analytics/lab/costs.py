"""Round-trip trading cost as a fraction of the trade value. These are ASSUMPTIONS, not quotes from any broker:
check them against your own broker's schedule or use a custom value."""

PROFILES = {
    "india_delivery": "India delivery (CNC) on NSE: STT, stamp duty, exchange and SEBI fees, DP charge, 18% GST and 0.05% slippage a side",
    "us_retail": "US retail: zero commission, SEC/FINRA sell-side fees and 0.05% slippage a side",
    "custom": "Your own round-trip cost in basis points (1 bp = 0.01%)",
}


def india_delivery(notional: float = 100_000.0) -> float:
    brok = 0.0  # most brokers charge nothing on delivery
    stt, stamp, txn, sebi, dp, slip = 0.002, 0.00015, 2 * 0.0000297, 2 * 0.000001, 15.93 / notional, 0.001
    gst = 0.18 * (brok + txn + sebi + dp)
    return brok + stt + stamp + txn + sebi + dp + gst + slip


def us_retail() -> float:
    return 0.001 + 0.0000278 + 0.00001  # slippage both sides + SEC fee on the sell + FINRA TAF (approx.)


def round_trip(profile: str, custom_bps: float | None = None) -> float:
    if profile == "india_delivery":
        return india_delivery()
    if profile == "us_retail":
        return us_retail()
    if profile == "custom":
        if custom_bps is None or not 0 <= custom_bps <= 500:
            raise ValueError("custom cost needs 0-500 basis points")
        return custom_bps / 10_000
    raise ValueError(f"unknown cost profile {profile!r}")


INDIAN_INDEXES = {"^NSEI", "^BSESN", "^NSEBANK", "^CNXIT", "^CNXFIN", "^CNXAUTO", "^CNXPHARMA", "^NSMIDCP"}


def is_india(symbol: str) -> bool:
    return symbol.endswith((".NS", ".BO")) or symbol in INDIAN_INDEXES


def default_profile(symbol: str) -> str:
    return "india_delivery" if is_india(symbol) else "us_retail"
