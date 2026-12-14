"""Natural-language alert parser. It produces a strictly validated AlertSpec for the user to confirm.

There is NO alert engine or notification system in TraderSolution yet: nothing here stores, schedules or sends anything.
Confirmed specs are returned to the client, which keeps them locally until an alert engine exists.
"""
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import AlertDraft, AlertParseRequest, AlertSpec, Envelope
from app.services.ai import runtime
from app.services.ai.common import clean_text, now_iso

CONDITIONS = {
    "price_above": "Price rises above `value`", "price_below": "Price falls below `value`",
    "crosses_above_sma": "Daily close crosses above the `period`-day simple moving average",
    "crosses_below_sma": "Daily close crosses below the `period`-day simple moving average",
    "rsi_above": "14-day RSI rises above `value` (0-100)", "rsi_below": "14-day RSI falls below `value` (0-100)",
    "day_change_pct_above": "Day change is above `value` percent", "day_change_pct_below": "Day change is below `value` percent (use a negative number for a fall)",
}

PROMPT = build(
    """Convert the user's alert request (data.user_input) into ONE alert using ONLY the conditions in data.supported_conditions.
alert = {"symbol": Yahoo-style ticker, "condition": one supported key, "value": number|null, "period": integer|null, "timeframe": "1D"}.
Use `period` only for the SMA conditions ("50-day SMA" -> 50). 'falls more than 2% in a day' -> day_change_pct_below with value -2.
Index names map to Yahoo symbols only when you are certain (NIFTY -> ^NSEI, S&P 500 -> ^GSPC); otherwise use the ticker the user wrote
or ask which exchange. Indian NSE stocks use the .NS suffix (Reliance -> RELIANCE.NS) only if the user clearly means NSE.
status: "ok" when fully specified; "needs_clarification" when a symbol, level or period is missing/ambiguous (ask up to 3 questions and
set alert null); "unsupported" when it needs something not in supported_conditions (support/resistance levels, news, multiple
conditions, intraday timeframes) - say why in unsupported_parts. Put a plain-English sentence describing the alert in explanation.""",
    """{"status": "ok|needs_clarification|unsupported", "alert": {"symbol": "...", "condition": "...", "value": 0, "period": null,
 "timeframe": "1D"}|null, "explanation": "...", "clarifying_questions": ["..."], "unsupported_parts": ["..."]}""",
)


def validate(out: AlertDraft, _data: dict) -> tuple[AlertDraft, list[str]]:
    """Strict schema + business rules; anything that fails becomes a clarification, never a half-valid alert."""
    if out.status != "ok":
        return out.model_copy(update={"alert": None}), []
    try:
        spec = AlertSpec.model_validate(out.alert or {})
        cond = spec.condition
        if cond.endswith("sma") and spec.period is None:
            raise ValueError("period required")
        if not cond.endswith("sma") and spec.value is None:
            raise ValueError("value required")
        if cond.startswith("rsi") and not 0 <= (spec.value or 0) <= 100:
            raise ValueError("rsi range")
        if cond.endswith("sma"):
            spec = spec.model_copy(update={"value": None})
        else:
            spec = spec.model_copy(update={"period": None})
    except (ValidationError, ValueError):
        return out.model_copy(update={"status": "needs_clarification", "alert": None,
                                      "clarifying_questions": out.clarifying_questions or ["Which symbol, condition and level should the alert use?"]}), \
            ["The AI produced an alert that did not pass validation; please clarify."]
    return out.model_copy(update={"alert": {**spec.model_dump(), "symbol": spec.symbol.upper()}}), []


def parse(db: Session, user: User, body: AlertParseRequest) -> Envelope[AlertDraft]:
    return runtime.run(db, user, purpose="alert_parse", system=PROMPT, task="Parse the alert request",
                      data={"supported_conditions": CONDITIONS}, schema=AlertDraft, data_ts=now_iso(), sources=["Alert condition catalog"],
                      user_input=clean_text(body.text, 300), max_tokens=500, regenerate=body.regenerate, post=validate,  # type: ignore[arg-type]
                      ttl=3600, computed={"engine_available": False, "conditions": CONDITIONS,
                                          "note": "No alert engine exists yet: confirming saves the rule in this browser only and no notification will be sent."})
