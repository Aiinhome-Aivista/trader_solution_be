"""Static catalogue of every provider evaluated, with the verification verdict.

Only ``production_approved`` providers have adapters and can be enabled. The others are listed so the status
endpoint / ops can see *why* they are off. Re-verify before changing a classification (see docs/event-provider-verification.md).
"""
from collections.abc import Callable
from dataclasses import dataclass

from app.core.config import get_settings
from app.providers.events.economic import central_banks, official_releases, showmytrades
from app.providers.events.ipo import ipos_markets, sec_edgar, xflot

APPROVED = "approved"
APPROVED_ATTR = "approved_with_attribution"
TECHNICAL = "technical_access_only"  # reachable by a program, but no licence for commercial display was found
PERMISSION = "permission_required"  # needs a key / registration / written permission / paid plan
RESTRICTED = "restricted"  # terms forbid the use
UNAVAILABLE = "unavailable"  # blocks automated clients or has no stable machine-readable format
ENABLEABLE = (APPROVED, APPROVED_ATTR)  # the only classifications that may run in production
CLASSIFICATIONS = (APPROVED, APPROVED_ATTR, TECHNICAL, PERMISSION, RESTRICTED, UNAVAILABLE)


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
    countries: tuple[str, ...] = ()  # ISO alpha-2 the provider *supports* (not proof it currently returns records)
    exchanges: tuple[str, ...] = ()
    source_format: str = ""
    auth: str = "none"  # none | api_key | registration | contact_user_agent
    licence: str = ""
    attribution_required: bool = False
    commercial_use: str = "unverified"  # permitted | not_permitted | unverified
    redistribution: str = "unverified"
    rate_limit: str = ""
    homepage: str = ""
    ready: Callable[[], bool] | None = None  # extra runtime gate (e.g. operator contact configured)

    @property
    def enabled(self) -> bool:
        if self.classification not in ENABLEABLE or not (self.setting and getattr(get_settings(), self.setting)):
            return False
        return self.ready() if self.ready else True

    @property
    def disabled_reason(self) -> str | None:
        if self.enabled:
            return None
        if self.classification not in ENABLEABLE:
            return f"classified {self.classification}"
        if not (self.setting and getattr(get_settings(), self.setting)):
            return "switched off by configuration"
        return "required operator configuration missing or invalid"


CATALOGUE: list[ProviderInfo] = [
    # ───────── economic ─────────
    ProviderInfo("ShowMyTrades", "economic", APPROVED_ATTR,
                 "USD, EUR, GBP, JPY, AUD, NZD, CAD, CHF, CNY; now-6h to +30 days; country derived from currency",
                 "Keyless; free incl. production; credit requested (shown in UI); 600 req/min/IP, 15-min server cache.",
                 "events_showmytrades_enabled", showmytrades.ATTRIBUTION, 30,
                 countries=("US", "EU", "GB", "JP", "AU", "NZ", "CA", "CH", "CN"), source_format="JSON REST",
                 licence="Published API docs: free, keyless, production use allowed with credit", attribution_required=True,
                 commercial_use="permitted", redistribution="permitted", rate_limit="600 req/min/IP", homepage="https://showmytrades.com"),
    ProviderInfo("Federal Reserve", "economic", APPROVED,
                 "US (FOMC meeting dates 2021-2027); date only - no time, forecast, actual or impact published",
                 "Official HTML calendar; Board content is public domain, cite the Board. Parsed, not an API: a layout change "
                 "raises a provider error and stored data keeps serving.",
                 "events_fed_calendar_enabled", central_banks.FED_ATTR, 360,
                 countries=("US",), source_format="HTML (parsed)", licence="Public domain (Board website policy)",
                 commercial_use="permitted", redistribution="permitted", rate_limit="polled every 6 h",
                 homepage=central_banks.FED_URL),
    ProviderInfo("European Central Bank", "economic", APPROVED_ATTR,
                 "Euro area (Governing Council monetary-policy meetings + press conferences); date only",
                 "Official HTML calendar; ECB disclaimer permits reproduction with source acknowledged. Parsed, not an API.",
                 "events_ecb_calendar_enabled", central_banks.ECB_ATTR, 360,
                 countries=("EU",), source_format="HTML (parsed)", licence="ECB copyright notice: reuse with acknowledgement of source",
                 attribution_required=True, commercial_use="permitted", redistribution="permitted", rate_limit="polled every 6 h",
                 homepage=central_banks.ECB_URL),
    ProviderInfo("UK Office for National Statistics", "economic", APPROVED_ATTR,
                 "GB statistical release calendar (RSS, timed releases); no forecast / previous / actual / impact",
                 "Official release-calendar RSS. ONS content is published under the Open Government Licence v3.0: commercial reuse "
                 "allowed with the attribution statement. The feed lists the next ~10 upcoming releases per request.",
                 "events_ons_calendar_enabled", official_releases.ONS_ATTR, 60,
                 countries=("GB",), source_format="RSS/XML", licence="Open Government Licence v3.0", attribution_required=True,
                 commercial_use="permitted", redistribution="permitted", rate_limit="polled hourly",
                 homepage="https://www.ons.gov.uk/releasecalendar"),
    ProviderInfo("US Census Bureau", "economic", APPROVED,
                 "US economic-indicator release calendar (timed, ET); no forecast / previous / actual / impact",
                 "Official HTML list; US federal government work (public domain). Parsed, not an API.",
                 "events_census_calendar_enabled", official_releases.CENSUS_ATTR, 60,
                 countries=("US",), source_format="HTML (parsed)", licence="US federal work, public domain (17 U.S.C. 105)",
                 commercial_use="permitted", redistribution="permitted", rate_limit="polled hourly",
                 homepage="https://www.census.gov/economic-indicators/"),
    ProviderInfo("US Bureau of Economic Analysis", "economic", APPROVED,
                 "US BEA release schedule (timed, ET; usually only the next few weeks); no forecast / previous / actual / impact",
                 "Official HTML table; US federal government work (public domain). Parsed, not an API.",
                 "events_bea_calendar_enabled", official_releases.BEA_ATTR, 60,
                 countries=("US",), source_format="HTML (parsed)", licence="US federal work, public domain (17 U.S.C. 105)",
                 commercial_use="permitted", redistribution="permitted", rate_limit="polled hourly", homepage=official_releases.BEA_URL),
    ProviderInfo("IBGE release calendar (Brazil)", "economic", TECHNICAL,
                 "BR (release calendar JSON, 2017-2027, local time)",
                 "Keyless JSON (servicodados.ibge.gov.br/api/v3/calendario) answers 200, but IBGE's terms/docs pages return 403/bot-wall "
                 "to automated clients so reuse terms could not be verified. Not enabled.",
                 countries=("BR",), source_format="JSON REST", licence="not verified (terms page blocked)", rate_limit="unknown",
                 homepage="https://servicodados.ibge.gov.br/api/docs/calendario"),
    ProviderInfo("Bank of England", "economic", RESTRICTED, "GB MPC dates",
                 "Site terms: personal / internal non-commercial use; reuse needs written permission. Not integrated.",
                 countries=("GB",), licence="Bank of England website terms", commercial_use="not_permitted"),
    ProviderInfo("BLS release schedule", "economic", UNAVAILABLE, "US labour/price releases",
                 "Schedule (ICS/HTML) answers 403 to automated clients; the keyless v1 API serves series values, not a calendar. "
                 "Not bypassed.", countries=("US",), source_format="ICS/HTML"),
    ProviderInfo("Reserve Bank of Australia", "economic", UNAVAILABLE, "AU",
                 "Calendar page answers 403 (Access Denied) to automated clients.", countries=("AU",)),
    ProviderInfo("Australian Bureau of Statistics", "economic", UNAVAILABLE, "AU",
                 "Future-releases page is script-rendered (no stable machine-readable list reachable without a browser). CC BY 4.0 "
                 "licence noted for later.", countries=("AU",), licence="CC BY 4.0 (site-wide, not re-checked for this page)"),
    ProviderInfo("Statistics Canada", "economic", UNAVAILABLE, "CA",
                 "Daily-release calendar HTML has no stable table markup; Open Government Licence - Canada applies but a parseable "
                 "format was not found.", countries=("CA",), licence="Open Government Licence - Canada"),
    ProviderInfo("Reserve Bank of India", "economic", UNAVAILABLE, "IN", "Site is behind bot protection; no calendar API found.",
                 countries=("IN",)),
    ProviderInfo("Bank of Canada / Banxico / HKMA / SARB / StatsSA / Eurostat / Destatis", "economic", UNAVAILABLE,
                 "CA, MX, HK, ZA, EU, DE",
                 "Verification probes: calendar URLs return 403/404 or a bot-wall (JavaScript challenge); no documented machine-readable "
                 "calendar was reachable. Not bypassed.", countries=("CA", "MX", "HK", "ZA", "EU", "DE")),
    ProviderInfo("Bank of Japan / Swiss National Bank / PBoC", "economic", TECHNICAL, "JP, CH, CN",
                 "HTML schedules respond, but reuse terms were not verified and no stable machine format exists. Candidates for a later "
                 "round; not enabled.", countries=("JP", "CH", "CN"), source_format="HTML"),
    ProviderInfo("XOOMAR", "economic", PERMISSION, "US government releases (BLS, DOL, Fed, ...)",
                 "Free licence is personal/academic/internal only; commercial use needs a paid plan + key. Disabled.",
                 auth="api_key", commercial_use="not_permitted"),
    ProviderInfo("PipAtlas", "economic", RESTRICTED, "n/a", "Terms limit use to personal/educational/non-commercial. Never used.",
                 commercial_use="not_permitted"),
    # ───────── IPO ─────────
    ProviderInfo("IPOs.markets", "ipo", APPROVED_ATTR,
                 "India only (NSE/BSE mainboard + SME), issues since 2008 (24 months served); no exchange field",
                 "Keyless; dataset declared free (schema.org isAccessibleForFree, MIT licence URL); underlying data (c) NSE/BSE/SEBI, "
                 "credit shown. No standalone ToS found - revisit if redistribution terms are published.",
                 "events_ipos_markets_enabled", ipos_markets.ATTRIBUTION, 30,
                 countries=("IN",), exchanges=("NSE", "BSE"), source_format="JSON", licence="Declared free / MIT (dataset metadata)",
                 attribution_required=True, commercial_use="permitted", redistribution="unverified", homepage="https://ipos.markets"),
    ProviderInfo("Xflot", "ipo", APPROVED_ATTR, "India (NSE/BSE), latest <=200 issues, adds lot size, GMP (unofficial), subscription",
                 "Keyless; published terms: attribute, poll <=1/min, carry disclaimer. GMP always labelled unofficial.",
                 "events_xflot_enabled", xflot.ATTRIBUTION, 30,
                 countries=("IN",), exchanges=("NSE", "BSE"), source_format="JSON REST",
                 licence="Published API terms (attribute + disclaimer)",
                 attribution_required=True, commercial_use="permitted", redistribution="permitted", rate_limit="<= 1 req/min",
                 homepage="https://www.xflot.com"),
    ProviderInfo("SEC EDGAR", "ipo", APPROVED,
                 "US registration filings (S-1, S-1/A, F-1, F-1/A, 424B4) via the EDGAR current-filings Atom feed; discovery only",
                 "Public-domain US government data. SEC fair access requires a declared operator contact (SEC_USER_AGENT) and <= 10 req/s; "
                 "the provider is disabled until a valid contact is configured. Records are 'regulatory_filing_detected' (IPO pipeline), "
                 "never confirmed IPOs. Parser built against the documented Atom format with recorded fixtures; not live-verified without "
                 "an operator contact.",
                 "events_sec_edgar_enabled", sec_edgar.ATTRIBUTION, 30,
                 countries=("US",), source_format="Atom/XML", auth="contact_user_agent", licence="US federal data, public domain",
                 commercial_use="permitted", redistribution="permitted", rate_limit="<= 10 req/s (we use ~5 per sync)",
                 homepage="https://www.sec.gov/edgar", ready=lambda: sec_edgar.configured_user_agent() is not None),
    ProviderInfo("Nasdaq.com public API", "ipo", TECHNICAL, "US",
                 "Undocumented web-app endpoint; its terms page could not be retrieved. No commercial licence found. Disabled.",
                 countries=("US",), exchanges=("NASDAQ", "NYSE"), source_format="JSON (undocumented)"),
    ProviderInfo("Exchange IPO pages (HKEX, JPX, Euronext)", "ipo", TECHNICAL, "HK, JP, FR/NL/BE/PT/IE",
                 "HTML pages respond to automated clients but they are website views with no machine-readable feed and no verified "
                 "licence for commercial redistribution. Not scraped.", countries=("HK", "JP", "FR"),
                 exchanges=("HKEX", "TSE", "Euronext"), source_format="HTML"),
    ProviderInfo("ASX / LSE / TSX / Deutsche Boerse / SGX / SSE / SZSE / Tadawul / JSE / B3 IPO lists", "ipo", UNAVAILABLE,
                 "AU, GB, CA, DE, SG, CN, SA, ZA, BR",
                 "Probed: pages 404, JavaScript-only, bot-protected or without a documented free feed (several exchanges sell this data). "
                 "No licence for automated reuse found.", countries=("AU", "GB", "CA", "DE", "SG", "CN", "SA", "ZA", "BR")),
    ProviderInfo("oanor IPO API", "ipo", PERMISSION, "unknown",
                 "oanor gateway requires an API key (x-oanor-key) and sign-up; no keyless access. Not integrated.", auth="api_key"),
    # ───────── dividends ─────────
    ProviderInfo("Nasdaq.com public API", "dividend", TECHNICAL, "US (calendar API answers without a key)",
                 "Undocumented web-app endpoint; its terms page could not be retrieved (404). No commercial licence found. Disabled.",
                 countries=("US",), exchanges=("NASDAQ", "NYSE"), source_format="JSON (undocumented)"),
    ProviderInfo("NSE India corporate-actions API", "dividend", TECHNICAL, "IN (NSE)",
                 "Answers a plain request, but it is the website's internal API; NSE sells its data and its terms page could not be "
                 "retrieved. Disabled.", countries=("IN",), exchanges=("NSE",), source_format="JSON (undocumented)"),
    ProviderInfo("B3 listed-companies proxy", "dividend", TECHNICAL, "BR (B3)",
                 "Website backend returns JSON (cash dividends by company) but is undocumented and carries no reuse licence. Disabled.",
                 countries=("BR",), exchanges=("B3",), source_format="JSON (undocumented)"),
    ProviderInfo("SmarterDividends", "dividend", PERMISSION, "US only (free tier: no key, 500 requests/day)",
                 "Docs state that displaying data in customer-facing apps needs the paid Business API with a commercial redistribution "
                 "licence; the free tier is not licensed for that. Disabled.", countries=("US",), source_format="JSON REST",
                 commercial_use="not_permitted", rate_limit="500 req/day (free)", homepage="https://smarterdividends.com"),
    ProviderInfo("Divr", "dividend", PERMISSION, "ES, US, GB, euro area, HK",
                 "Free tier still needs an API key / registration. Excluded per the no-registration rule.", auth="registration",
                 countries=("ES", "US", "GB", "HK")),
    ProviderInfo("Yahoo Finance", "dividend", RESTRICTED, "US + 6 Indian large caps via a fixed 33-symbol list; next ex-date/yield only",
                 "Terms forbid commercial reuse and automated collection. Runs only in development "
                 "(EVENTS_ALLOW_UNLICENSED_PROVIDERS), never in production by default.", countries=("US", "IN"),
                 commercial_use="not_permitted"),
    ProviderInfo("FMP / Finnhub dividends", "dividend", PERMISSION, "global (plan dependent)",
                 "Keyed, not keyless: used only when an operator supplies a licensed key (FMP_API_KEY / FINNHUB_API_KEY).", auth="api_key"),
    ProviderInfo("Company investor-relations feeds", "dividend", UNAVAILABLE, "per issuer",
                 "No controlled issuer registry exists yet; IR sites have per-site terms and no common format. "
                 "Expand issuer by issuer only where a feed (RSS/JSON) and its licence are individually verified."),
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
