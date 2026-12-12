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
