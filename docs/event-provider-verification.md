# Event provider verification report — 2026-12-12

Method: real unauthenticated HTTPS requests from the backend host (honest `TradersSolution/…` User-Agent, no cookies,
no keys), response inspection, and reading the providers' published docs/terms. Nothing was bypassed: a 403 is treated as "not available".

| Provider | Category | HTTP (no key) | Classification | Enabled |
|---|---|---|---|---|
| ShowMyTrades | economic | 200 | **Production approved** (attribution) | yes |
| IPOs.markets | ipo | 200 | **Production approved** (see caveat) | yes |
| Xflot | ipo | 200 | **Production approved** (attribution, ≤1 req/min, disclaimer) | yes |
| XOOMAR | economic | 200 (10/min, 5000/day) | **Restricted** – free licence is personal/academic/internal only | no |
| PipAtlas | economic | not called | **Restricted** – non-commercial terms | no |
| EarningsNxt | earnings | **403** on `/api/v1/calendar`, `/api`, `/terms` | **Unavailable** – cannot verify access, coverage or licence | no |
| oanor IPO API | ipo | gateway 404 without key | **Restricted** – `x-oanor-key` + sign-up required | no |

## ShowMyTrades — `GET https://showmytrades.com/api/public/calendar/v1?impact=all&days=30`
* Docs: `/docs/api/economic-calendar` ("free, no API key"; 600 req/min/IP; server cache 15 min; ETag supported; `days` 1–30; window starts now−6h).
* Response: `{server_time, generated_at, from, to, count, events[], attribution{required:false,text,url}}`.
  Event: `{ts, time, currency, impact(high|medium|low|holiday), title, forecast, previous, actual, id, status(scheduled|tentative|moved), moved_from, period, confidence, forecast_updated_at}`.
* Mapping: `ts→timestamp (UTC)`, `title→eventName`, `currency→currency` (+country derived: USD US, EUR EU, GBP GB, JPY JP, AUD AU, NZD NZ, CAD CA, CHF CH, CNY CN), `impact→High/Medium/Low` (holiday → unknown/null), `""→null`, `id→providerEventId`.
* Observed: 255 events / 7 days, all 9 currencies present (EUR 68, USD 60, GBP 37, JPY 27, CAD 18, NZD 16, AUD 15, CNY 7, CHF 7).
* Limits: **no country field** (derived from currency), **no unit field** (embedded in value strings), no history beyond 6 h (we keep history in our DB), no event description.
* Licence: docs say the API is free in exchange for a visible credit ("Data from ShowMyTrades"); the calendar response says `attribution.required:false`. **No standalone ToS page was found** (404) — attribution is shown in the UI; re-check if redistribution terms are published.

## IPOs.markets — `GET https://ipos.markets/data/issues_index.json` (also `calendar.json`, a month→slug index we do not need)
* Keyless, ETag, `Cache-Control: max-age=300`, open CORS; docs page says "No auth, no rate limit". 1.3 MB, 3,361 issues (mainboard 1,762 / SME 1,599) since 2008.
* Issue: `{slug,name,board,offer_type,partly_paid,stage,symbol,open,close,listing,band,price,size,sub,gain,year,sector,note,status,cmp,cmp_gain,anchor_pct}`.
* Mapping: `open/close/listing→openDate/closeDate/listingDate`, `band→priceBandLow/High` (strings like `Rs.175 to Rs.180`, `120.00 - 127.00`, `Rs.99`), `size→issueSizeCr` (₹ crore), `sub→subscriptionX`, `gain→listingGainPct`, `price→finalPrice`, `board→board`, status derived from dates (stage flag only as fallback).
* Limits: **India only; no exchange field; no lot size; no GMP.** 518 issues have no open date; undated pipeline items (DRHP/SEBI-observation) are skipped. We serve the last 24 months.
* Licence: dataset JSON-LD declares `isAccessibleForFree:true` and an MIT licence URL; site footer says "Official data © NSE · BSE · SEBI · registrars". No ToS page exists (`/terms` serves the SPA shell). **Caveat:** the underlying exchange data carries its owners' rights; we credit the source. Commercial redistribution of the raw dataset is not explicitly granted in prose — treat as approved for display with attribution, revisit if terms appear.

## Xflot — `GET https://www.xflot.com/api/public/market/ipos?limit=200`
* `/api-docs` ("Free · no key · no signup"): terms in three lines — **attribute Xflot with a link, poll ≤ 1/min, carry the disclaimer**. GMP is documented as unofficial/unverifiable.
* Response: `{ok,count,disclaimer,ipos[]}`; IPO: `{id,slug,name,board,status(UPCOMING|OPEN|CLOSED|LISTED),lifecycle{…conflicted},exchange,symbol,sector,registrar,priceMin,priceMax,lotSize,issueSizeCr,openDate,closeDate,allotmentDate,listingDate,lastGmp,lastGmpPct,gmpSources,gmpSpread,gmpDisputed,lastSubX,issuePrice,listingPrice,listingGainPct,updatedAt}`.
* Observed: 60 default / ≤200 max; all NSE; mainboard + SME; `lifecycle.conflicted` shows stage/date disagreements exist (we trust dates).
* Used for: lot size, exchange, **GMP (always labelled unofficial)**, subscription gaps. Polled at most every 5 min in-process (30 min by schedule).

## Rejected / not integrated
* **XOOMAR** — works without a key, but ToS §3: free licence = personal, academic and internal use; no use inside a paid product; commercial licence requires a paid plan.
* **PipAtlas** — terms restrict to personal/educational/non-commercial (per task brief). Never called.
* **EarningsNxt** — every path incl. its terms returns 403 (Vercel firewall) to non-browser clients. Not worked around. **Consequence: there is no approved keyless earnings provider**; earnings keep the pre-existing keyed providers (Finnhub/FMP, only when keys are configured) plus stored data.
* **oanor** — marketplace gateway: key + sign-up (`x-oanor-key`). Excluded by the task's own rule.

## Coverage summary
Economic: 9 currency areas only (no India, Brazil, etc.). IPO: India (NSE/BSE, mainboard+SME) only; no US/EU/other IPO source passed verification. Earnings: whatever keyed provider is configured; none by default.

---

# Global round (2026-12-12): dividends, economic, IPO — scope excludes earnings

Same method (honest User-Agent, no keys/cookies, read the terms). Full machine-readable verdicts: `app/providers/events/registry.py`
(`GET /api/v1/events/providers/status`). Measured, per-country coverage: `GET /api/v1/events/coverage`.

## Verdicts

| Source | Category | No-key access | Licence finding | Verdict |
|---|---|---|---|---|
| Federal Reserve FOMC calendar (HTML) | economic | 200 | "public domain … may be copied and distributed without permission"; cite the Board | **Approved** (date only) |
| ECB Governing Council calendar (HTML) | economic | 200 | Disclaimer & copyright: reproduction with source acknowledged | **Approved** (date only) |
| ShowMyTrades (see above) | economic | 200 | free, credit | **Approved** |
| Bank of England | economic | 200 | terms: personal/internal non-commercial use; reuse needs permission | **Restricted** |
| BLS schedule (ICS/HTML) | economic | **403** | US public domain, but automated access blocked; keyless v1 API = series values, not a calendar | **Unavailable** |
| RBA calendar | economic | **403** | — | **Unavailable** |
| RBI | economic | bot-protected | — | **Unavailable** |
| BoJ / SNB / BoC / PBoC | economic | pages respond (BoC terms 403) | reuse terms not verified; no machine format | **Not integrated** (candidates) |
| Yahoo Finance | dividend | 200 | terms ban commercial reuse and automated collection | **Restricted** (dev only) |
| Nasdaq.com web API | dividend, IPO | 200 | internal web API; terms page not retrievable (404); no licence | **Commercial permission unclear** – disabled |
| NSE corporate-actions web API | dividend | 200 | internal web API; NSE sells its data; terms not retrievable | **Commercial permission unclear** – disabled |
| FMP / Finnhub | dividend | needs key | keyed, operator-supplied | optional, not keyless |
| Xflot public API | dividend | — | exposes only IPOs, deals, briefs, scoreboard — no dividends, no US/EU IPO endpoint | n/a |
| SEC EDGAR filings | IPO (US filings) | 200 on `data.sec.gov`; `www.sec.gov` index 403 after a burst | public domain, but fair-access rules need an operator contact in the User-Agent | **Not integrated** until configured |
| IPOs.markets, Xflot (see above) | IPO | 200 | see above | **Approved** (India) |

## Coverage actually delivered (measured live, 2026-12-12)

* **Economic:** 9 of 36 target countries/areas have data: US, EU, GB, JP, CA, AU, NZ, CH, CN (685 events across 2026-12→2027-03). Central-bank meeting dates: **Fed and ECB only**. Missing: BoE, BoJ, RBI, PBoC, RBA, BoC, SNB meeting calendars and every other country (India, Brazil, Korea, Gulf, Africa, Nordics, …).
  Official rows are date-only (`allDay`), carry no forecast/actual/impact, and are collapsed into a timed provider row for the same decision when one exists.
* **IPO:** India only (NSE/BSE) via IPOs.markets + Xflot. **No** US, Canada, UK, EU, Japan, HK, China, Australia, Singapore, Middle East, Brazil or Africa source passed verification.
* **Dividends:** **no approved keyless source exists** among the candidates tested. The old behaviour (a fixed 33-symbol list, 27 US + 6 Indian, via Yahoo quote data) is a licence problem, not global coverage; it now runs only in development (`EVENTS_ALLOW_UNLICENSED_PROVIDERS` to override). In production the dividend calendar serves stored data and any licensed key-based provider an operator configures (FMP/Finnhub); coverage shows what is really stored.
* Acceptance criteria 1 and 3 ("dividends not US-only", "IPOs international") are therefore **not met** with free, commercially usable sources; this report documents the gap rather than faking it. Closing it needs paid/licensed data (e.g. FMP, exchange feeds) or a written permission from NSE/Nasdaq.

---

# Zero-budget round (2026-12-12): dividends, economic, IPO — no paid plan, key, login or scraping workaround

Rule applied: a public endpoint is not a licence. Only `approved` / `approved_with_attribution` providers can run (enforced in
`registry.ProviderInfo.enabled`, so a settings flag cannot switch on anything else). Classification scale:
`approved`, `approved_with_attribution`, `technical_access_only` (reachable, no licence for commercial display found),
`permission_required` (key / registration / paid plan / written permission), `restricted` (terms forbid), `unavailable`
(blocks automated clients or no stable machine format). Probes used an honest `TradersSolution-ProviderCheck/1.0` User-Agent.

## Research matrix

| Provider | Cat. | Result of probe | Auth | Licence found | Verdict |
|---|---|---|---|---|---|
| ShowMyTrades | economic | JSON 200 | none | free incl. production, credit | approved_with_attribution (enabled) |
| Federal Reserve FOMC | economic | HTML 200 | none | public domain | approved (enabled) |
| ECB Governing Council | economic | HTML 200 | none | reuse with source acknowledged | approved_with_attribution (enabled) |
| **UK ONS release calendar** | economic | RSS 200, 10 upcoming items per request, UTC times | none | Open Government Licence v3.0 | approved_with_attribution (**new, enabled**) |
| **US Census Bureau calendar** | economic | HTML 200, 164 timed rows to 2027 | none | US federal work, public domain | approved (**new, enabled**) |
| **US BEA schedule** | economic | HTML 200, next ~4 releases | none | US federal work, public domain | approved (**new, enabled**) |
| IBGE (Brazil) calendar | economic | JSON 200 (2,454 items) | none | terms/docs pages 403 / bot wall: not verifiable | technical_access_only (not enabled) |
| BoJ, SNB, PBoC | economic | HTML 200 | none | not verified, no machine format | technical_access_only |
| Bank of England | economic | HTML | none | personal / non-commercial only | restricted |
| BLS, RBA, RBI | economic | 403 / bot protection | - | - | unavailable (not bypassed) |
| ABS, StatCan | economic | script-rendered / no table markup | none | CC BY 4.0 / OGL-Canada noted | unavailable (no stable format) |
| BoC, Banxico, HKMA, SARB, StatsSA, Eurostat, Destatis | economic | 403 / 404 / JS challenge | - | - | unavailable |
| XOOMAR / PipAtlas | economic | - | key / - | non-commercial | permission_required / restricted |
| IPOs.markets, Xflot | ipo | JSON 200 (India only) | none | declared free + credit / published terms | approved_with_attribution (enabled) |
| **SEC EDGAR current-filings Atom** | ipo | built on documented format + recorded fixtures; **not live-called** (see below) | declared contact User-Agent | US government public domain | approved, **disabled until `SEC_USER_AGENT` is valid** |
| Nasdaq.com API | ipo, dividend | undocumented web backend | none | none found | technical_access_only |
| HKEX / JPX / Euronext IPO pages | ipo | HTML 200 | none | no reuse licence verified, no feed | technical_access_only |
| ASX, LSE, TSX, Deutsche Börse, SGX, SSE, SZSE, Tadawul, JSE, B3 IPO lists | ipo | 404 / JS-only / bot-protected | - | - | unavailable |
| NSE corporate-actions, B3 listed-companies proxy | dividend | JSON 200 (website backends) | none | none; NSE sells data | technical_access_only |
| SmarterDividends | dividend | free tier: no key, 500/day, US only | none | customer-facing display needs the paid Business API licence | permission_required |
| Divr | dividend | free key required | registration | - | permission_required (excluded) |
| Yahoo Finance | dividend | works | none | forbids commercial / automated use | restricted (dev-only, isolated) |
| FMP / Finnhub | dividend | keyed | api_key | per plan | permission_required |
| Company IR feeds | dividend | no controlled registry | - | per issuer | unavailable until verified issuer by issuer |

## SEC EDGAR — what is and is not claimed

* Feed: `https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=<form>&output=atom` for S-1, S-1/A, F-1, F-1/A, 424B4
  (5 requests per sync, throttled to < 10 req/s, 30-minute snapshot cache, one row per accession number).
* The operator contact comes only from `SEC_USER_AGENT`; nothing is hardcoded. Missing, malformed or placeholder
  values (`example.com`, `yourdomain.com`…) keep the provider off and **no request is ever sent**.
* I did **not** call EDGAR live: no operator contact is configured here and I will not invent or reuse a personal address. The parser
  is verified against recorded fixtures of the documented Atom layout only. First production run: set `SEC_USER_AGENT`,
  watch `GET /api/v1/events/providers/status` for “SEC EDGAR”, and fix the parser if the live layout differs.
* Records are `recordType = regulatory_filing_detected`, stage from the form (S-1/F-1 → Filed, *-/A → Registration pending, 424B4 →
  Pricing announced). A filing is not a confirmed IPO (S-1/F-1 also cover resale/follow-on registrations); no listing date, price,
  ticker or exchange is ever inferred. They are never merged with confirmed IPO rows and are hidden from the default calendar
  view; `?status=Filed` or `?record_type=regulatory_filing_detected` shows them, each linking to its EDGAR filing index.

## Sync schedule (Celery beat)

Economic 30 min · IPO 30 min · dividends 60 min · coverage refresh hourly · provider health 5 min. Adapter snapshot cache,
ETag conditional requests, bounded retries, stale fallback to stored rows are unchanged.

## Remaining gaps (not papered over)

* Economic has timed official releases only for US, GB and (via ShowMyTrades) 9 currencies' countries; no verified free source
  for the other target countries (BR, IN, ZA, MX, AU, CA, KR, SG, HK, SA, AE…). Next candidates to verify manually: IBGE terms,
  Statistics Canada daily release (OGL-Canada), ABS (CC BY 4.0), BoJ, Eurostat release calendar, RBI/MoSPI via a permitted channel.
* Dividends: **no enabled provider** — every global source found is unlicensed, keyed or undocumented. The calendar shows an honest
  no-data state; stored history is retained. Next: per-exchange official announcement feeds (e.g. an exchange that publishes a
  documented open feed), and a controlled issuer registry for company IR RSS.
* IPO: India (two providers) + US filing discovery once `SEC_USER_AGENT` is set. No exchange IPO list passed licence verification.
