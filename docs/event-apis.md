# Events API (internal) — `/api/v1/events`

All endpoints: existing rate limit (90 req/min/IP), validated query params, no raw provider payloads, `502` only when the
provider is down **and** nothing is stored. Responses carry a transparency block:
`stale, warning, attributions[], coverage, lastSuccessfulSync, source, asOf, dataKind:"delayed"`.

| Endpoint | Filters |
|---|---|
| `GET /economic` | `from_date,to_date,country,currency,region,impact,category,q,tz,page,page_size(≤200)` |
| `GET /earnings` | `from_date,to_date,symbol,exchange,sector,timing,bucket(all\|today\|upcoming\|past),q,page,page_size(≤200)` |
| `GET /ipos` | `from_date,to_date,country,exchange,symbol,industry,q,status,sort_by(expectedDate\|companyName\|status),sort_order(asc\|desc),page,page_size(≤200)` |
| `GET /providers/status` | — (provider, category, classification, enabled, availability, lastSuccessfulSync, lastFailedSync, latestError, latestDataTimestamp, coverage) |

IPO `status` values: `Upcoming, Open, Closing Soon, Closed, Listed, Withdrawn` plus the virtual filters `Recently Listed`
(listed ≤30 days ago) and `Historical` (listed earlier). "Closing Soon" = open and closes today/tomorrow (IST).
IPO GMP fields (`gmp, gmpPct, gmpDisputed`) are always `gmpClassification:"unofficial"`.

Sync: Celery beat — economic 15 min, earnings 30 min, IPOs 30 min, provider-health check 5 min (reads sync logs, no provider traffic).
Adapters additionally reuse their last snapshot for 15 min (ShowMyTrades, IPOs.markets) / 5 min (Xflot) and use ETag `If-None-Match`.
Cache: Redis (in-process fallback) per module; DB is the durable store. Locks: `acquire_job_lock` per job. Failures never delete rows.
Config: `EVENTS_SHOWMYTRADES_ENABLED`, `EVENTS_IPOS_MARKETS_ENABLED`, `EVENTS_XFLOT_ENABLED`, `EVENTS_HTTP_TIMEOUT_SECONDS`, `EVENTS_HTTP_MAX_RETRIES`, `EVENTS_STALE_AFTER_SECONDS`.


## Zero-budget round additions

* Every economic, dividend and IPO row may carry `sourceUrl` (publisher page / filing). Only `https://` URLs are rendered as links.
* `GET /ipos?record_type=confirmed_ipo|regulatory_filing_detected`, `status=Filed|Registration pending|Pricing announced|Closed|Listed|...`,
  `sort_by=filingDate`. IPO items add `recordType`, `pipelineStage`, `filingForm`, `filingDate`, `registrantId`. The default view
  (no status / dates) lists confirmed IPOs only.
* `GET /providers/status` items add: `countries`, `exchanges`, `sourceFormat`, `authRequirement`, `licence`, `attributionRequired`,
  `commercialUse`, `redistribution`, `rateLimit`, `homepage`, `disabledReason`; `classification` is one of
  `approved | approved_with_attribution | technical_access_only | permission_required | restricted | unavailable`.
* `GET /coverage` (extended in place; `?refresh=true` recomputes) per category: `providerCount`, `registeredProviders`,
  `supportedCountries`, `coveredCountries` (stored records), `freshCountries` (newest record within `freshWithinDays`=7 of today),
  `coveragePct`, `freshPct`, `lastRefresh`, `missingCountries`, `licensing[]`, and per country
  `status: covered | stale | supported_no_data | no_provider`, `supportedBy`, `returnedRecords`, `fresh`, `latestRecordDate`.
