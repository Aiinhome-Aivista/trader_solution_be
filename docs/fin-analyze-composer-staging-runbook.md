# FIN_ANALYZE Composer — Staging Execution Runbook & Acceptance Guide

> **Scope:** Controlled staging validation of `POST /api/v1/ai/financial/analyze` with `FIN_ANALYZE_COMPOSER_ENABLED=true`.
> **Rule:** Keep `FIN_ANALYZE_COMPOSER_ENABLED=false` (default) in production. Do **not** flush Redis or change cache TTL/version (`FIN_ANALYZE_PROMPT_VERSION = "1.1.0"`).

---

## 1. Staging Preflight Checklist

Set `STAGING_BASE_URL` (for example, `http://127.0.0.1:8000` for local/staging process) and ensure no production `.env` is modified.

1. **Application version & working tree:**
   ```bash
   git rev-parse --short HEAD
   git status --short
   ```
2. **Database & Redis readiness:**
   ```bash
   curl -fsS "${STAGING_BASE_URL}/api/v1/health"
   curl -fsS "${STAGING_BASE_URL}/api/v1/health/ready"
   ```
   Confirm `"status": "ready"`, `"mysql": "up"`, and `"redis": "up"`.
3. **Authenticate (register or login) to obtain a bearer token (do not log or commit the token):**
   ```bash
   TOKEN=$(curl -fsS -X POST "${STAGING_BASE_URL}/api/v1/auth/login" \
     -H "Content-Type: application/json" \
     -d '{"email":"<STAGING_USER_EMAIL>","password":"<STAGING_USER_PASSWORD>"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
   ```
4. **Verify LLM & AI budget status:**
   ```bash
   curl -fsS "${STAGING_BASE_URL}/api/v1/ai/status" -H "Authorization: Bearer ${TOKEN}"
   ```
   Confirm configured LLM provider and non-zero remaining token budget.
5. **Enable feature flag in staging ONLY and verify loaded runtime setting:**
   - Set `FIN_ANALYZE_COMPOSER_ENABLED=true` in the staging environment/process configuration and restart/reload the backend service.
   - Verify the **loaded** runtime setting (not just `.env` text):
     ```bash
     python3 -c "from app.core.config import get_settings; print('fin_analyze_composer_enabled=', get_settings().fin_analyze_composer_enabled)"
     ```
   - Confirm production remains `fin_analyze_composer_enabled=False`.

---

## 2. Execution Matrix

All requests target `POST ${STAGING_BASE_URL}/api/v1/ai/financial/analyze` with `Authorization: Bearer ${TOKEN}` and `Content-Type: application/json`.

| # | Scenario | Minimal Payload | Expected HTTP & Response | Expected Logs (`app.ai`) | Pass Criteria |
|---|---|---|---|---|---|
| 1 | **US-listed equity** (complete data, e.g. `AAPL`) | `{"symbol":"AAPL","period":"annual","limit":5,"regenerate":false}` | `200`, `meta.cached=false`, `meta.confidence` (`Medium` or `Low` if restricted/rejected), valid `FinancialAnalysis` | `path=composer feature_flag=True`, `ai composer audit ...`, `ai fin_analyze post_validation ... executed=True`, `cache=miss` | Validated response; no prompt/evidence leaks in logs |
| 2 | **Indian-listed equity** (`INR` evidence, e.g. `RELIANCE.NS` or `TCS.NS`) | `{"symbol":"RELIANCE.NS","period":"annual","limit":5,"regenerate":false}` | `200`, INR figures grounded, `meta.confidence` governed | `path=composer`, `post_validation ... executed=True`, `cache=miss` | Currency (`INR`) preserved; no US market inference |
| 3 | **Incomplete fundamentals** | `{"symbol":"<INCOMPLETE_SYM>","period":"annual","limit":5,"regenerate":false}` | `200` (with `missing_data` / warnings) or `404` if all statements absent | `post_validation` logs `unresolved_claims` / `confidence_downgrades` | Incomplete lineage never promoted to `High` or `accepted_claim_ids` |
| 4 | **Unknown market observation timestamp** (e.g. FMP/Finnhub profile) | `{"symbol":"<FMP_OR_FINNHUB_SYM>","period":"annual","limit":5,"regenerate":false}` | `200`, `confidence` capped at `Medium` when restricted evidence cited | `post_validation` logs `confidence_downgrades >= 1`, `final_confidence=Medium` | Unknown freshness remains `Medium` cap; never `High` |
| 5 | **Repeated identical request (Redis cache hit)** | Repeat Scenario 1 payload (`"regenerate":false`) | `200`, `meta.cached=true`, identical `result`, `meta.confidence`, `meta.warnings` | `path=composer`, `cache=hit`; **NO** `ai fin_analyze post_validation` log | Cache hit returns validated response without re-running post-hook |
| 6 | **Unsupported / invalid symbol** | `{"symbol":"INVALID_SYM_999","period":"annual","limit":5,"regenerate":false}` | `400` / `404` / `502` (provider error) | `path=composer`; no silent fallback to legacy | Clean error status; no unhandled 500 |
| 7 | **Provider fallback / conflicting observations** *(if reproducible)* | `{"symbol":"<CONFLICT_SYM>","period":"annual","limit":5,"regenerate":false}` | `200` with conflict/discrepancy warnings and downgraded confidence | `post_validation` reflects `rejected_claims` / `confidence_downgrades` | Conflicting evidence never accepted as verified |
| 8 | **LLM timeout / provider failure** *(if safely reproducible)* | `{"symbol":"AAPL","period":"annual","limit":5,"regenerate":true}` (with simulated timeout/bad key in isolated staging) | `502` (`The AI provider returned an error.` or validation error) | `ai fin_analyze failure ... stage=llm_execution` or `schema_validation` | Exception propagated; no silent fallback to legacy |
| 9 | **Feature-flag disable & legacy rollback** | `{"symbol":"AAPL","period":"annual","limit":5,"regenerate":false}` after setting flag `false` | `200`, legacy `ANALYZE` path used | `ai fin_analyze route capability=fin_analyze path=legacy feature_flag=False` | Legacy path restored; separate cache namespace |

### Client-Bypass Check
Send `{"symbol":"AAPL","use_composer":true}` while `FIN_ANALYZE_COMPOSER_ENABLED=false`. Confirm route logs still show `path=legacy feature_flag=False`.

---

## 3. Cache Acceptance Procedure (No Redis Flush)

1. Execute Scenario 1 (`regenerate=false`) -> confirm `meta.cached=false`, `cache=miss`, and `ai fin_analyze post_validation ... executed=True`.
2. Immediately repeat Scenario 1 (`regenerate=false`) -> confirm `meta.cached=true`, `cache=hit`, identical `meta.confidence` and `meta.warnings`, and **zero** `ai fin_analyze post_validation` log lines for the repeat request.
3. After disabling the flag (Section 4), repeat Scenario 1 -> confirm `path=legacy`, `meta.cached=false` on first legacy call (separate namespace without `composition_hash`).

---

## 4. Rollback Procedure

1. Set `FIN_ANALYZE_COMPOSER_ENABLED=false` in staging configuration.
2. Restart/reload the staging backend process.
3. Verify the loaded runtime setting:
   ```bash
   python3 -c "from app.core.config import get_settings; print('fin_analyze_composer_enabled=', get_settings().fin_analyze_composer_enabled)"
   ```
   Confirm `False`.
4. Submit a `POST /api/v1/ai/financial/analyze` request.
5. Confirm route logs show `ai fin_analyze route capability=fin_analyze path=legacy feature_flag=False`.
6. Confirm legacy behavior (`use_composer=False`) is restored without flushing Redis.
7. Confirm `POST /api/v1/ai/financial/ask` and Market Pulse (`POST /api/v1/ai/market/pulse`) remain unaffected.

---

## 5. Redacted Evidence Template

Record one block per scenario without API keys, tokens, raw prompts, or full `EvidenceBundle` payloads:

```text
- Scenario ID: <1..9>
- Execution Timestamp (UTC): <YYYY-MM-DDTHH:MM:SSZ>
- Application Version (git SHA): <sha>
- Symbol & Asset Class: <SYMBOL> / equities
- Provider / Source: <FMP | Yahoo Finance | Finnhub>
- Evidence Freshness & Eligibility: <fresh | stale | unknown | mixed>
- Calculation Lineage Status: <complete | incomplete | mixed>
- Validation Status: <valid | valid_with_warnings | rejected>
- Final Confidence: <High | Medium | Low>
- Cache Result: <hit | miss | n/a>
- Post-Validation Executed: <true | false>
- HTTP Status: <code>
- Redacted Log Excerpts:
  - <ai fin_analyze route ...>
  - <ai fin_analyze post_validation ...>
  - <ai fin_analyze composer cache ...>
```

---

## 6. Acceptance Criteria

Staging acceptance is **PASSED** only when **all** of the following are observed against the real staging deployment:
- Authenticated HTTP requests succeed against real MySQL, Redis, fundamental providers, and LLM provider.
- Cache miss runs post-validation once; repeat request hits Redis (`meta.cached=true`) without re-running post-validation.
- Privacy check confirms no prompt text, raw evidence, or credentials appear in logs.
- Disabling `FIN_ANALYZE_COMPOSER_ENABLED` cleanly restores `path=legacy`, leaving `financial.ask()` and Market Pulse unaffected.
- Production configuration remains `FIN_ANALYZE_COMPOSER_ENABLED=false`.

---

## 7. Environment-Specific Details Not Established in Repo

- Staging base URL / hostname and staging user credentials (`STAGING_BASE_URL`, `<STAGING_USER_EMAIL>`, `<STAGING_USER_PASSWORD>`).
- Staging process manager / reload command (e.g., `systemd` / `uvicorn` restart command).
- Live provider API keys (`FMP_API_KEY`, `FINNHUB_API_KEY`, `GEMINI_API_KEY` / `OPENROUTER_API_KEY`) configured in staging.
