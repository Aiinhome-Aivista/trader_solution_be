"""Target-market list for the coverage report.

This is the *wish list* only. A market is reported as covered solely when rows from a verified provider are actually stored
(see ``app.services.coverage_service``); nothing here asserts support. Add countries/exchanges by editing this file.
"""

# ISO-3166 alpha-2 (``EU`` = euro area) -> display name. The names are what coverage reports show.
TARGET_COUNTRIES: dict[str, str] = {
    # North America
    "US": "United States", "CA": "Canada", "MX": "Mexico",
    # Europe
    "GB": "United Kingdom", "DE": "Germany", "FR": "France", "CH": "Switzerland", "NL": "Netherlands", "ES": "Spain", "IT": "Italy",
    "SE": "Sweden", "NO": "Norway", "DK": "Denmark", "FI": "Finland", "EU": "Euro area",
    # Asia-Pacific
    "IN": "India", "CN": "China", "JP": "Japan", "HK": "Hong Kong", "KR": "South Korea", "SG": "Singapore", "AU": "Australia",
    "TW": "Taiwan", "NZ": "New Zealand",
    # Middle East
    "AE": "United Arab Emirates", "SA": "Saudi Arabia", "QA": "Qatar", "KW": "Kuwait", "IL": "Israel",
    # South America
    "BR": "Brazil", "AR": "Argentina", "CL": "Chile", "CO": "Colombia",
    # Africa
    "ZA": "South Africa", "EG": "Egypt", "NG": "Nigeria",
}

TARGET_EXCHANGES: dict[str, list[str]] = {
    "dividend": [
        "NYSE", "NASDAQ", "TSX", "LSE", "Euronext", "Deutsche Boerse", "SIX", "NSE", "BSE", "TSE", "HKEX", "SSE", "SZSE", "ASX", "SGX",
    ],
    "ipo": [
        "NASDAQ", "NYSE", "TSX", "LSE", "AIM", "Euronext", "Deutsche Boerse", "NSE", "BSE", "TSE", "HKEX", "SSE", "SZSE", "ASX", "SGX",
        "Tadawul", "ADX", "B3", "JSE",
    ],
}

# Country-name spellings used by providers/reference data -> alpha-2, so stored rows can be matched to the target list.
_ALIASES = {
    "UNITED STATES": "US", "USA": "US", "UNITED KINGDOM": "GB", "UK": "GB", "SOUTH KOREA": "KR", "KOREA": "KR", "HONG KONG": "HK",
    "UAE": "AE", "UNITED ARAB EMIRATES": "AE", "EURO AREA": "EU", "EUROZONE": "EU",
}


def to_alpha2(value: str | None) -> str | None:
    """Normalise a provider country value (code or name) to alpha-2 if it is a known target country, else None."""
    v = (value or "").strip()
    if not v:
        return None
    up = v.upper()
    if up in TARGET_COUNTRIES:
        return up
    if up in _ALIASES:
        return _ALIASES[up]
    for code, name in TARGET_COUNTRIES.items():
        if name.upper() == up:
            return code
    return None
