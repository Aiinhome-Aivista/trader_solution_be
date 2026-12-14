"""Portfolio intelligence.

TraderSolution has NO portfolio/holdings/transactions models or APIs yet, so there is no stored portfolio to analyse and none is invented.
This module analyses holdings the user supplies in the request (symbol, quantity, optional cost): values come from live quotes, weights and
concentration are computed here, and the model only interprets them. When portfolio storage is built, replace `holdings` with that source.
"""
from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import Envelope, PortfolioAnalysis, PortfolioRequest
from app.services import market_service as ms
from app.services.ai import runtime
from app.services.ai.common import age_warning, iso, prune, valid_symbol

PROMPT = build(
    """Describe this user-supplied portfolio from data only. allocation_observations: weights by position/sector (data.positions,
data.by_sector). concentration_risks: the largest position, top-3 share, sector concentration (data.concentration). diversification:
number of positions and currencies/sectors covered. performance_notes: unrealised gain/loss only where cost_basis was supplied; say
that history, drawdown and factor exposure are not available. scenario_risks: qualitative 'what if the largest sector falls' reasoning
using data weights only; never produce loss figures you were not given. limitations: what is missing (no transaction history, no
historical returns, no factor data, sectors unknown for some positions). This is a description of the holdings, not personal advice.""",
    """{"summary": "...", "allocation_observations": ["..."], "concentration_risks": ["..."], "diversification": ["..."],
 "performance_notes": ["..."], "scenario_risks": ["..."], "limitations": ["..."], "confidence": "High|Medium|Low"}""",
)


def analyze(db: Session, user: User, body: PortfolioRequest) -> Envelope[PortfolioAnalysis]:
    merged: dict[str, dict] = {}
    for h in body.holdings:
        s = valid_symbol(h.symbol)
        m = merged.setdefault(s, {"qty": 0.0, "cost": 0.0, "has_cost": True})
        m["qty"] += h.quantity
        if h.cost_basis is None:
            m["has_cost"] = False
        else:
            m["cost"] += h.quantity * h.cost_basis
    try:
        quotes = {q["symbol"].upper(): q for q in ms.quotes(list(merged))}
    except ms.UpstreamError:
        quotes = {}
    warns, rows = [], []
    for s, m in merged.items():
        q = quotes.get(s)
        if not q or not q.get("price"):
            warns.append(f"No live price for {s}; it is excluded from weights.")
            continue
        val = m["qty"] * q["price"]
        rows.append(prune({"symbol": s, "name": q.get("name"), "sector": q.get("sector") or None, "currency": q.get("currency"),
                           "quantity": m["qty"], "price": q["price"], "market_value": round(val, 2),
                           "unrealised_pl_pct": round((val / m["cost"] - 1) * 100, 2) if m["has_cost"] and m["cost"] else None,
                           "quote_asof": q.get("asOf")}))
    if not rows:
        from fastapi import HTTPException
        raise HTTPException(503, "No live prices are available for the supplied holdings.")
    currencies = {r.get("currency") for r in rows}
    if len(currencies) > 1:
        warns.append("Holdings are in several currencies; weights below are NOT converted to a common currency and are unreliable.")
    total = sum(r["market_value"] for r in rows)
    for r in rows:
        r["weight_pct"] = round(r["market_value"] / total * 100, 2)
    rows.sort(key=lambda r: -r["weight_pct"])
    sectors: dict[str, float] = {}
    for r in rows:
        sectors[r.get("sector") or "Unknown"] = sectors.get(r.get("sector") or "Unknown", 0) + r["weight_pct"]
    if "Unknown" in sectors:
        warns.append("Sector is unknown for some positions, so sector concentration is understated.")
    data = {"positions": rows, "total_market_value": round(total, 2), "position_count": len(rows),
            "by_sector": [{"sector": k, "weight_pct": round(v, 2)} for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])],
            "concentration": {"largest_position": rows[0]["symbol"], "largest_position_weight_pct": rows[0]["weight_pct"],
                              "top3_weight_pct": round(sum(r["weight_pct"] for r in rows[:3]), 2)},
            "not_available": ["transaction history", "historical returns / drawdown", "factor exposures"]}
    asof = max((r.get("quote_asof") or 0 for r in rows), default=0)
    if (w := age_warning(asof, 3 * 86400, "The newest quote")):
        warns.append(w)
    return runtime.run(db, user, purpose="portfolio_analyze", system=PROMPT, task="Portfolio composition and risk description", data=data,
                       schema=PortfolioAnalysis, data_ts=iso(asof), sources=["Holdings supplied by the user", "Live quotes (delayed)"],
                       warnings=warns, max_tokens=1500, user_scoped=True, regenerate=body.regenerate, ttl=300, computed=data)
