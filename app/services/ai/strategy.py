"""Strategy Lab AI: plain-English -> a validated pick from the engine's own catalog, and a critique of a finished backtest.

The engine has a fixed catalog (strategies x exit rules), not a free-form DSL, so the model can only SELECT ids from that catalog.
Anything it returns is validated against the catalog; the user reviews and edits it before the existing backtester runs.
"""
import numpy as np
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.analytics.lab import costs
from app.analytics.lab.strategies import BY_ID, EXITS, STRATEGIES, allowed_exits
from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import (
    BacktestCritique,
    CritiqueRequest,
    Envelope,
    StrategyBuildRequest,
    StrategyDraft,
)
from app.services import lab_service as lab
from app.services.ai import runtime
from app.services.ai.common import clean_text, now_iso, valid_symbol

BUILD = build(
    """Map the trader's description (data.user_input) onto the platform's backtest engine. The engine can run ONLY one entry
strategy from data.catalog.strategies combined with one exit rule from that strategy's allowed exits (strategy.exits). Pick the single
closest strategy_id and an allowed exit_id. For each part of the description, add an explanation item: part = the user's words,
maps_to = what the chosen engine rule actually does (copy its 'rule' text), supported=false if the engine cannot do it.
Set status:
- "ok": a catalog strategy matches the entry idea (list unsupported extras in unsupported_parts; do not pretend they are applied).
- "needs_clarification": the description is too vague or ambiguous to choose; ask up to 3 clarifying_questions; leave ids null.
- "unsupported": nothing in the catalog resembles it (e.g. intraday, options, shorting, custom indicator maths); say what is missing.
Never output code, formulas or ids that are not in the catalog. symbol: only if the user named one (use the ticker as written), else null.
cost_profile: only a profile id from data.catalog.cost_profiles if the user mentioned costs, else null. Record guesses in assumptions.""",
    """{"status": "ok|needs_clarification|unsupported", "name": "short name", "strategy_id": "id|null", "exit_id": "id|null",
 "symbol": "TICKER|null", "cost_profile": "id|null", "explanation": [{"part": "...", "maps_to": "...", "supported": true}],
 "clarifying_questions": ["..."], "unsupported_parts": ["..."], "assumptions": ["..."]}""",
)

CRITIQUE = build(
    """Critique this finished backtest using ONLY data.result. Never change or improve the numbers and never suggest the strategy will
perform as well in future. Cover: strengths; weaknesses; risk_observations (drawdown vs return, loss size, trade count);
overfitting_indicators (few trades, in-sample vs out-of-sample gap in data.result.split, one lucky trade, parameters chosen after
looking); market_condition_sensitivity (compare strategy with buy-and-hold and note that regimes were not tested if no data);
further_testing (out-of-sample, other symbols, costs, walk-forward). Sharpe ratio, exposure and trade distribution are only discussed
if present in data; otherwise say they were not computed. Trade counts below 30 mean low statistical confidence.""",
    """{"summary": "...", "strengths": ["..."], "weaknesses": ["..."], "risk_observations": ["..."],
 "overfitting_indicators": ["..."], "market_condition_sensitivity": ["..."], "further_testing": ["..."],
 "confidence": "High|Medium|Low"}""",
)


def catalog_for_prompt() -> dict:
    return {
        "strategies": [{"id": s.id, "name": s.name, "kind": s.kind, "rule": s.rule, "exits": [e.id for e in allowed_exits(s)]} for s in STRATEGIES],
        "exits": [{"id": e.id, "name": e.name, "rule": e.rule} for e in EXITS],
        "cost_profiles": list(costs.PROFILES),
    }


def validate_draft(out: StrategyDraft, data: dict) -> tuple[StrategyDraft, list[str]]:
    """Business rules: ids must exist, the exit must be allowed for the strategy, cost profile must exist."""
    warns: list[str] = []
    u = {}
    if out.status == "ok":
        st = BY_ID.get(out.strategy_id or "")
        if st is None:
            warns.append("The AI chose a strategy that does not exist in the engine; please pick one manually.")
            u.update(status="needs_clarification", strategy_id=None, exit_id=None)
        else:
            ex = {e.id for e in allowed_exits(st)}
            if out.exit_id not in ex:
                u["exit_id"] = sorted(ex)[0]
                warns.append("The suggested exit rule is not valid for that strategy and was replaced; please review it.")
    elif out.status != "ok":
        u.update(strategy_id=None, exit_id=None)
    if out.cost_profile and out.cost_profile not in costs.PROFILES:
        u["cost_profile"] = None
        warns.append("Unknown cost profile ignored.")
    if out.symbol:
        try:
            u["symbol"] = valid_symbol(out.symbol)
        except HTTPException:
            u["symbol"] = None
    return out.model_copy(update=u), warns


def build_strategy(db: Session, user: User, body: StrategyBuildRequest) -> Envelope[StrategyDraft]:
    data = {"catalog": catalog_for_prompt(), "selected_symbol": valid_symbol(body.symbol) if body.symbol else None}
    return runtime.run(db, user, purpose="strategy_build", system=BUILD, task="Map the description to a catalog strategy", data=data,
                       schema=StrategyDraft, data_ts=now_iso(), sources=["Strategy Lab catalog"], user_input=clean_text(body.description, 600),
                       max_tokens=900, regenerate=body.regenerate, post=validate_draft,  # type: ignore[arg-type]
                       ttl=3600)


def _split(trades: list[dict]) -> dict | None:
    """In-sample (first 70% of trades by date) vs out-of-sample (last 30%): computed here so the model never does arithmetic."""
    if len(trades) < 10:
        return None
    ts = sorted(trades, key=lambda t: t["entry_date"])
    k = int(len(ts) * 0.7)

    def agg(xs):
        net = np.array([t["net_pct"] for t in xs])
        return {"trades": len(xs), "win_rate_pct": round(float((net > 0).mean() * 100), 1), "avg_net_pct": round(float(net.mean()), 2)}

    return {"in_sample_first_70pct_of_trades": agg(ts[:k]), "out_of_sample_last_30pct": agg(ts[k:])}


def critique_context(res: dict) -> tuple[dict, list[str]]:
    trades = res["trades"]
    net = np.array([t["net_pct"] for t in trades]) if trades else np.array([])
    wins, losses = net[net > 0], net[net <= 0]
    years = None
    if res.get("from") and res.get("to"):
        years = max((np.datetime64(res["to"]) - np.datetime64(res["from"])).astype(int) / 365.25, 0.01)
    days_in = sum(t["days"] for t in trades) if trades else 0
    result = {
        "symbol": res["symbol"], "strategy": res["strategy"]["name"], "entry_rule": res["strategy"]["rule"], "exit_rule": res["exit"]["rule"],
        "period": f"{res['from']} to {res['to']}", "bars": res["bars"], "capital": res["capital"],
        "round_trip_cost_pct": res["cost"]["round_trip_pct"], "benchmark": res["benchmark"],
        "stats": res["stats"], "curve_stats": res["curve_stats"],
        "avg_winning_trade_pct": round(float(wins.mean()), 2) if len(wins) else None,
        "avg_losing_trade_pct": round(float(losses.mean()), 2) if len(losses) else None,
        "winning_trades": int(len(wins)), "losing_trades": int(len(losses)),
        "trades_per_year": round(len(trades) / years, 1) if years and trades else None,
        "days_in_market_total": days_in,
        "share_of_calendar_days_in_market_pct": round(days_in / (years * 365.25) * 100, 1) if years and days_in else None,
        "split": _split(trades),
        "not_computed": ["Sharpe ratio", "per-regime performance"],
    }
    warns = []
    if len(trades) < 30:
        warns.append(f"Only {len(trades)} trades: results have low statistical significance.")
    return {"result": {k: v for k, v in result.items() if v is not None}}, warns


def critique(db: Session, user: User, body: CritiqueRequest) -> Envelope[BacktestCritique]:
    """Re-runs the existing backtester server-side (never trusts figures sent by the browser) and critiques the output."""
    sym = valid_symbol(body.symbol)
    try:
        res = lab.backtest(sym, body.strategy, body.exit, body.cost, body.cost_bps, body.capital)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except lab.NotEnoughHistory as e:
        raise HTTPException(422, f"Not enough price history for a backtest: {e}") from None
    except lab.UpstreamError:
        raise HTTPException(502, "Market data provider unavailable") from None
    data, warns = critique_context(res)
    return runtime.run(db, user, purpose="backtest_critique", system=CRITIQUE, task="Critique the backtest", data=data,
                       schema=BacktestCritique, data_ts=res.get("to"), sources=["Strategy Lab backtest engine"], warnings=warns,
                       max_tokens=1500, regenerate=body.regenerate, ttl=3600,
                       computed={"stats": data["result"]["stats"], "curve_stats": data["result"]["curve_stats"],
                                 "split": data["result"].get("split")})
