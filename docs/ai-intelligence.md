# AI intelligence layer

## Provider
OpenRouter through the existing OpenAI-compatible client (`app/llm/client.py`, factory `app/llm/providers/openrouter.py`, router `app/llm/router.py`).
Model slug verified against `https://openrouter.ai/api/v1/models`: **`google/gemma-4-31b-it`** (variants `:free`, `:tee` exist).
The key stays in the backend `.env`; the frontend never sees it.

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `openrouter` | `openrouter`, `gemini`, `local`, or `auto` (legacy: every configured provider) |
| `LLM_FALLBACK_PROVIDERS` | empty | Only providers listed here are tried after the primary fails. Empty = no silent model switch |
| `OPENROUTER_API_KEY` | empty | Required |
| `OPENROUTER_MODEL` | `google/gemma-4-31b-it` | Change without code edits |
| `OPENROUTER_BASE_URL` / `OPENROUTER_SITE_URL` / `OPENROUTER_APP_NAME` | openrouter.ai / empty / TradersSolution | Sent as base URL, `HTTP-Referer`, `X-Title` |
| `LLM_TIMEOUT` | 60 | Seconds |
| `LLM_MAX_RETRIES` | 2 | Transient failures only (timeout, 429, 5xx, upstream error bodies) |
| `LLM_MAX_OUTPUT_TOKENS` | 2048 | Hard cap per completion |
| `LLM_DAILY_TOKEN_BUDGET` | 200000 | Per user per UTC day; 0 disables |
| `AI_RATE_LIMIT_PER_MINUTE` | 30 | Per client on `/ai/*` |
| `AI_REGENERATE_COOLDOWN_SECONDS` | 5 | Blocks tight regenerate loops |

Errors: 401/403 -> "key rejected"; 404 -> "model not available"; transient -> 503. Logs hold provider, model, token counts and latency only.

## Endpoints (all `POST /api/v1/ai/...`, authenticated)
`/financial/analyze`, `/financial/ask`, `/news/sentiment`, `/news/briefing`, `/events/explain`, `/charts/explain`, `/strategy/build`,
`/strategy/critique`, `/options/insights`, `/market/pulse`, `/intelligence/briefing`, `/portfolio/analyze`, `/alerts/parse`; `GET /usage`, `GET /status`.
Existing `/research/narrate` and `/screen/parse` are unchanged.

Every response is `{ "result": <feature schema>, "meta": {...}, "data": {...|null} }`.
`meta`: `model, provider, generated_at, data_timestamp, confidence (High|Medium|Low), warnings[], unverified_numbers[], sources[], disclaimer, cached`.
`data` holds figures computed by code (options metrics, positions, backtest stats). Schemas: `app/schemas/ai_insights.py`.
Any request accepts `"regenerate": true` to bypass the cache (subject to the cooldown).

Example:
```
POST /api/v1/ai/financial/analyze   {"symbol":"AAPL","period":"annual","limit":5}
-> {"result":{"overall_assessment":"Moderately Strong","summary":"...","strengths":[],"risks":[],
   "metrics_analysis":[{"metric":"...","reported":"...","interpretation":"..."}],"missing_data":[]},
   "meta":{"provider":"openrouter","model":"google/gemma-4-31b-it","confidence":"Medium","warnings":[],...},"data":null}
```

## How a request runs (`app/services/ai/runtime.py`)
cache lookup (key = purpose + prompt version + model + all input data + user scope, so changed data never reuses an old analysis; Redis with in-process fallback)
-> daily budget check -> shared router -> JSON parse -> strict schema validation (one corrective retry; both calls billed)
-> business-rule hook (known tickers, catalog ids, supplied price levels, alert schema) -> numeric verification -> usage record -> envelope.

Prompts live next to each capability; the shared safety preamble is `app/llm/prompts/__init__.py`.
Untrusted text (articles, user prose) is stripped of control/bidi characters, length-capped and sent only as JSON data.

## Numeric verification
`app/llm/verify.py` (existing `unverified_numbers` untouched; `unverified_in_output` added for structured output). Every number in the model's output must match a number in the supplied data within rounding. Unmatched figures are listed in `meta.unverified_numbers`, add a warning and force confidence to Low. Derived figures (growth, FCF conversion, surprise, in/out-of-sample split, options ratios) are computed in code so the model can quote them.

## Known limitations
- The strategy builder selects from the Strategy Lab catalog (23 entries, 7 exits); it cannot create new rules. Sharpe ratio is not computed by the engine.
- Alerts: no alert engine exists. Rules are parsed/validated and saved in the browser only; nothing notifies.
- Portfolio: no portfolio models exist. Holdings are entered by the user (stored in the browser); no history, drawdown or factor data.
- Options: no futures/term-structure data. Open interest is typically previous-day and data is delayed.
- Sector breadth on the dashboard comes from the page's loaded universe.
- Real OpenRouter responses have not been exercised (no key yet); tests mock the provider.
- Pre-existing: `tests/test_market_smc.py` errors (`ms._cache` missing) predate this work.
- In Git Bash, Vitest fails to start for all files; run frontend tests from PowerShell or cmd.
