"""Static catalogue of every provider evaluated, with the verification verdict.

Only ``production_approved`` providers have adapters and can be enabled. The others are listed so the status
endpoint / ops can see *why* they are off. Re-verify before changing a classification (see docs/event-provider-verification.md).
"""
from dataclasses import dataclass

from app.core.config import get_settings
from app.providers.events.economic import showmytrades
from app.providers.events.ipo import ipos_markets, xflot

APPROVED = "production_approved"
UNCLEAR = "commercial_permission_unclear"
RESTRICTED = "restricted"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    category: str
    classification: str
    coverage: str
    note: str
    setting: str | None = None  # Settings attribute that toggles it (approved providers only)
    attribution: dict | None = None
    refresh_minutes: int = 0

    @property
    def enabled(self) -> bool:
        return self.classification == APPROVED and bool(self.setting and getattr(get_settings(), self.setting))


CATALOGUE: list[ProviderInfo] = [
    ProviderInfo("ShowMyTrades", "economic", APPROVED,
                 "USD, EUR, GBP, JPY, AUD, NZD, CAD, CHF, CNY; now-6h to +30 days; country derived from currency",
                 "Keyless; free incl. production; credit requested (shown in UI); 600 req/min/IP, 15-min server cache.",
                 "events_showmytrades_enabled", showmytrades.ATTRIBUTION, 15),
    ProviderInfo("XOOMAR", "economic", RESTRICTED, "US government releases (BLS, DOL, Fed, ...)",
                 "Free licence is personal/academic/internal only; commercial use needs a paid plan + key. Disabled."),
    ProviderInfo("PipAtlas", "economic", RESTRICTED, "n/a", "Terms limit use to personal/educational/non-commercial. Never used."),
    ProviderInfo("EarningsNxt", "earnings", UNAVAILABLE, "unknown",
                 "https://earningsnxt.ai (API, docs and terms) answered HTTP 403 to unauthenticated server requests; access, "
                 "coverage and licence could not be verified. Not bypassed. Earnings keep using the existing keyed providers."),
    ProviderInfo("IPOs.markets", "ipo", APPROVED,
                 "India only (NSE/BSE mainboard + SME), issues since 2008 (24 months served); no exchange field",
                 "Keyless; dataset declared free (schema.org isAccessibleForFree, MIT licence URL); underlying data (c) NSE/BSE/SEBI, "
                 "credit shown. No standalone ToS found - revisit if redistribution terms are published.",
                 "events_ipos_markets_enabled", ipos_markets.ATTRIBUTION, 30),
    ProviderInfo("Xflot", "ipo", APPROVED, "India (NSE/BSE), latest <=200 issues, adds lot size, GMP (unofficial), subscription",
                 "Keyless; published terms: attribute, poll <=1/min, carry disclaimer. GMP always labelled unofficial.",
                 "events_xflot_enabled", xflot.ATTRIBUTION, 30),
    ProviderInfo("oanor IPO API", "ipo", RESTRICTED, "unknown",
                 "oanor gateway requires an API key (x-oanor-key) and sign-up; no keyless access. Not integrated."),
]


def info(name: str) -> ProviderInfo | None:
    return next((p for p in CATALOGUE if p.name == name), None)


def attributions_for(sources: list[str]) -> list[dict]:
    out = []
    for s in sources:
        p = info(s)
        if p and p.attribution:
            out.append({"provider": p.name, **p.attribution})
    return out
