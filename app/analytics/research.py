"""Rules-based company note built from fundamentals: what the business is, how results are moving, finances,
valuation against sector peers, strengths and weaknesses, and a transparent factor score.

Every statement carries the number it rests on and every threshold is in this file. Nothing is predicted and no
opinion is invented. The score is a descriptive summary of five factors, not a rating or a recommendation.
Ideas follow market-lab's research note (github.com/heysanjeevv/market-lab, MIT) but work for any Yahoo-listed market.
"""

from datetime import date
from statistics import median

FINANCIAL_SECTORS = {"Financial Services", "Financials"}


def _n(x):
    return x if isinstance(x, (int, float)) and x == x else None


def lin(v, a, b):
    """Map v from [a, b] to [0, 10], clipped. a > b is allowed (reversed scale: lower is better)."""
    v = _n(v)
    if v is None:
        return None
    return round(max(0.0, min(10.0, (v - a) / (b - a) * 10)), 1)


def big(x, currency=None):
    """12.3 billion USD style text, so generated prose can copy it verbatim."""
    x = _n(x)
    if x is None:
        return None
    for div, name in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if abs(x) >= div:
            return f"{x / div:.2f} {name}" + (f" {currency}" if currency else "")
    return f"{x:,.0f}" + (f" {currency}" if currency else "")


def pct(x, d=1):
    return None if _n(x) is None else f"{x * 100:.{d}f}%"


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 1) if xs else None


def _growth(new, old):
    new, old = _n(new), _n(old)
    return None if new is None or not old or old < 0 else new / old - 1


def _trim(text: str | None, n: int = 600) -> str | None:
    if not text:
        return None
    if len(text) <= n:
        return text
    cut = text[:n]
    return cut[: cut.rfind(". ") + 1] or cut.rstrip() + "…"


def _by_date(points):
    return {p["date"]: p["value"] for p in points or []}


def quarters(series: dict) -> list[dict]:
    rev, gp = _by_date(series.get("revenue_q")), _by_date(series.get("gross_q"))
    op, ni = _by_date(series.get("op_income_q")), _by_date(series.get("net_income_q"))
    out = []
    for d in sorted(set(rev) | set(ni) | set(op))[-5:]:
        r = rev.get(d)
        out.append(
            {
                "date": d,
                "revenue": r,
                "gross_profit": gp.get(d),
                "operating_income": op.get(d),
                "net_income": ni.get(d),
                "op_margin": op.get(d) / r if r and op.get(d) is not None else None,
                "net_margin": ni.get(d) / r if r and ni.get(d) is not None else None,
            }
        )
    return out


def _yoy(qs: list[dict], key: str):
    """Latest quarter against the quarter about a year earlier, looked up by date (Yahoo's series can skip quarters)."""
    if len(qs) < 2:
        return None
    last = qs[-1]
    d = date.fromisoformat(last["date"])
    prev = next((q for q in qs[:-1] if 330 <= (d - date.fromisoformat(q["date"])).days <= 400), None)
    return _growth(last[key], prev[key]) if prev else None


def annual(series: dict) -> list[dict]:
    rev, ni, fcf = _by_date(series.get("revenue_y")), _by_date(series.get("net_income_y")), _by_date(series.get("fcf_y"))
    return [{"date": d, "revenue": rev.get(d), "net_income": ni.get(d), "fcf": fcf.get(d)} for d in sorted(set(rev) | set(ni) | set(fcf))]


def _cagr(rows: list[dict]):
    pts = [r for r in rows if r["revenue"]]
    if len(pts) < 3 or pts[0]["revenue"] <= 0:
        return None
    yrs = (date.fromisoformat(pts[-1]["date"]) - date.fromisoformat(pts[0]["date"])).days / 365.25
    return (pts[-1]["revenue"] / pts[0]["revenue"]) ** (1 / yrs) - 1 if yrs >= 1.5 else None


def peer_table(peers: list[dict]) -> list[dict]:
    out = []
    for p in peers:
        s, st, f, pr = p["summary"], p["stats"], p["fin"], p["price"]
        pe = _n(s.get("trailingPE"))
        out.append(
            {
                "symbol": p["symbol"],
                "name": pr.get("shortName") or pr.get("longName") or p["symbol"],
                "pe": pe if pe and pe > 0 else None,
                "forward_pe": _n(s.get("forwardPE")),
                "pb": _n(st.get("priceToBook")),
                "ps": _n(s.get("priceToSalesTrailing12Months")),
                "op_margin": _n(f.get("operatingMargins")),
                "roe": _n(f.get("returnOnEquity")),
                "market_cap": _n(pr.get("marketCap")) or _n(s.get("marketCap")),
            }
        )
    return out


def _vs_peers(me: dict, peers: list[dict]) -> list[dict]:
    rows = []
    for key, label in (("pe", "P/E (trailing)"), ("forward_pe", "P/E (forward)"), ("pb", "Price / book"), ("ps", "Price / sales")):
        vals = [p[key] for p in peers if p[key] and p[key] > 0]
        mid = median(vals) if len(vals) >= 3 else None
        v = me.get(key)
        rows.append(
            {
                "key": key,
                "label": label,
                "value": v,
                "peer_median": mid,
                "diff_pct": (v / mid - 1) if v and v > 0 and mid else None,
                "peers_used": len(vals),
            }
        )
    return rows


def _flags(n: dict) -> list[dict]:
    f: list[dict] = []
    add = lambda tone, title, detail: f.append({"tone": tone, "title": title, "detail": detail})  # noqa: E731
    r, q, h, v, m = n["results"], n["quality"], n["health"], n["valuation"], n["market"]
    fin = n["business"]["financial"]
    g = r["yoy"].get("revenue")
    if g is not None:
        if g >= 0.10:
            add("good", "Growing sales", f"Latest quarter revenue {pct(g)} above a year earlier")
        elif g <= -0.05:
            add("bad", "Shrinking sales", f"Latest quarter revenue {pct(g)} versus a year earlier")
    ni = r["yoy"].get("net_income")
    if ni is not None and ni <= -0.10:
        add("bad", "Falling profit", f"Latest quarter net income {pct(ni)} versus a year earlier")
    elif ni is not None and ni >= 0.15:
        add("good", "Rising profit", f"Latest quarter net income {pct(ni)} above a year earlier")
    if r["quarters"] and (r["quarters"][-1]["net_income"] or 0) < 0:
        add("bad", "Loss-making", "The latest quarter shows a net loss")
    if _n(q["op_margin"]) is not None and q["op_margin"] >= 0.20:
        add("good", "High operating margin", f"Operating margin {pct(q['op_margin'])}")
    if _n(q["net_margin"]) is not None and 0 <= q["net_margin"] < 0.05:
        add("bad", "Thin net margin", f"Net margin {pct(q['net_margin'])}")
    if _n(q["roe"]) is not None:
        if q["roe"] >= 0.15:
            add("good", "Strong return on equity", f"ROE {pct(q['roe'])}")
        elif q["roe"] < 0.05:
            add("bad", "Weak return on equity", f"ROE {pct(q['roe'])}")
    if not fin:
        if _n(h["debt_to_equity"]) is not None:
            if h["debt_to_equity"] <= 50:
                add("good", "Low debt", f"Debt is {h['debt_to_equity']:.0f}% of equity")
            elif h["debt_to_equity"] >= 150:
                add("bad", "Heavy debt", f"Debt is {h['debt_to_equity']:.0f}% of equity")
        if _n(h["current_ratio"]) is not None:
            if h["current_ratio"] >= 1.5:
                add("good", "Comfortable liquidity", f"Current ratio {h['current_ratio']:.2f}")
            elif h["current_ratio"] < 1:
                add("bad", "Tight liquidity", f"Current ratio {h['current_ratio']:.2f}, below 1")
    fcf = next((a["fcf"] for a in reversed(r["annual"]) if a["fcf"] is not None), None)
    if fcf is not None:
        add("good" if fcf > 0 else "bad", "Positive free cash flow" if fcf > 0 else "Negative free cash flow", "Latest full year")
    d = next((x for x in v["vs_peers"] if x["key"] == "pe" and x["diff_pct"] is not None), None)
    if d and d["diff_pct"] <= -0.20:
        add("good", "Cheaper than peers", f"P/E {d['value']:.1f} vs sector peer median {d['peer_median']:.1f} ({pct(d['diff_pct'], 0)})")
    elif d and d["diff_pct"] >= 0.30:
        add("bad", "Pricier than peers", f"P/E {d['value']:.1f} vs sector peer median {d['peer_median']:.1f} (+{d['diff_pct'] * 100:.0f}%)")
    if m["price"] and m["dma200"]:
        above = m["price"] > m["dma200"]
        add(
            "good" if above else "bad",
            "Above 200-day average" if above else "Below 200-day average",
            f"Price {m['price']:.2f} vs 200-day average {m['dma200']:.2f}",
        )
    if m["price"] and m["high52"]:
        off = 1 - m["price"] / m["high52"]
        if off <= 0.05:
            add("good", "Near 52-week high", f"{off * 100:.1f}% below the high")
        elif off >= 0.25:
            add("bad", "Far below 52-week high", f"{off * 100:.1f}% below the high")
    return f


def _score(n: dict) -> dict:
    r, q, h, v, m = n["results"], n["quality"], n["health"], n["valuation"], n["market"]
    fin = n["business"]["financial"]
    pe = next((x for x in v["vs_peers"] if x["key"] == "pe"), {})
    dma = (m["price"] / m["dma200"] - 1) if m["price"] and m["dma200"] else None
    pos = (
        ((m["price"] - m["low52"]) / (m["high52"] - m["low52"]))
        if m["price"] and m["low52"] is not None and m["high52"] and m["high52"] > m["low52"]
        else None
    )
    rev_g = r["yoy"].get("revenue") if r["yoy"].get("revenue") is not None else n["fin"].get("revenue_growth")
    ear_g = r["yoy"].get("net_income") if r["yoy"].get("net_income") is not None else n["fin"].get("earnings_growth")
    factors = [
        ("growth", "Growth", [("Revenue growth", rev_g, lin(rev_g, -0.05, 0.25)), ("Earnings growth", ear_g, lin(ear_g, -0.10, 0.30))]),
        (
            "profitability",
            "Profitability",
            [
                ("Operating margin", q["op_margin"], lin(q["op_margin"], 0.0, 0.30)),
                ("Return on equity", q["roe"], lin(q["roe"], 0.0, 0.25)),
            ],
        ),
        (
            "health",
            "Financial health",
            []
            if fin
            else [
                ("Debt / equity %", h["debt_to_equity"], lin(h["debt_to_equity"], 200, 20)),
                ("Current ratio", h["current_ratio"], lin(h["current_ratio"], 0.8, 2.0)),
            ],
        ),
        (
            "value",
            "Value",
            [("P/E vs peers", pe.get("diff_pct"), lin(pe.get("diff_pct"), 0.6, -0.4))]
            if pe.get("diff_pct") is not None
            else [("Forward P/E", v["metrics"].get("forward_pe"), lin(v["metrics"].get("forward_pe"), 40, 12))],
        ),
        (
            "momentum",
            "Price trend",
            [("Vs 200-day average", dma, lin(dma, -0.15, 0.20)), ("Position in 52-week range", pos, lin(pos, 0, 1))],
        ),
    ]
    out = []
    for key, label, parts in factors:
        s = _mean([p[2] for p in parts])
        out.append({"key": key, "label": label, "score": s, "inputs": [{"label": a, "value": b} for a, b, _ in parts if b is not None]})
    have = [f["score"] for f in out if f["score"] is not None]
    return {
        "total": round(sum(have) / len(have) * 10) if len(have) >= 3 else None,
        "factors": out,
        "method": (
            "Each factor is 0-10 from fixed thresholds on the inputs shown; the total is their average x10. "
            "Descriptive only, not a rating."
        ),
    }


def build(c: dict, peers: list[dict]) -> dict:
    pr, pf, sm, st, fn = c["price"], c["profile"], c["summary"], c["stats"], c["fin"]
    sector = pf.get("sector")
    financial = sector in FINANCIAL_SECTORS
    qs = quarters(c["series"])
    ann = annual(c["series"])
    me = {
        "pe": _n(sm.get("trailingPE")),
        "forward_pe": _n(sm.get("forwardPE")),
        "pb": _n(st.get("priceToBook")),
        "ps": _n(sm.get("priceToSalesTrailing12Months")),
    }
    price = _n(pr.get("regularMarketPrice")) or _n(fn.get("currentPrice"))
    tgt = _n(fn.get("targetMeanPrice"))
    note = {
        "symbol": c["symbol"],
        "name": pr.get("longName") or pr.get("shortName") or c["symbol"],
        "currency": pr.get("currency"),
        "exchange": pr.get("exchangeName"),
        "business": {
            "sector": sector,
            "industry": pf.get("industry"),
            "country": pf.get("country"),
            "employees": _n(pf.get("fullTimeEmployees")),
            "website": pf.get("website"),
            "summary": _trim(pf.get("longBusinessSummary")),
            "financial": financial,
        },
        "market": {
            "price": price,
            "market_cap": _n(pr.get("marketCap")) or _n(sm.get("marketCap")),
            "high52": _n(sm.get("fiftyTwoWeekHigh")),
            "low52": _n(sm.get("fiftyTwoWeekLow")),
            "dma50": _n(sm.get("fiftyDayAverage")),
            "dma200": _n(sm.get("twoHundredDayAverage")),
            "beta": _n(sm.get("beta")),
            "dividend_yield": _n(sm.get("dividendYield")),
        },
        "results": {
            "quarters": qs,
            "annual": ann,
            "revenue_cagr": _cagr(ann),
            "yoy": {"revenue": _yoy(qs, "revenue"), "net_income": _yoy(qs, "net_income")},
        },
        "quality": {
            "gross_margin": _n(fn.get("grossMargins")),
            "op_margin": _n(fn.get("operatingMargins")),
            "net_margin": _n(fn.get("profitMargins")),
            "roe": _n(fn.get("returnOnEquity")),
            "roa": _n(fn.get("returnOnAssets")),
        },
        "health": {
            "debt_to_equity": None if financial else _n(fn.get("debtToEquity")),
            "current_ratio": None if financial else _n(fn.get("currentRatio")),
            "total_cash": _n(fn.get("totalCash")),
            "total_debt": _n(fn.get("totalDebt")),
            "free_cash_flow": _n(fn.get("freeCashflow")),
        },
        "fin": {"revenue_growth": _n(fn.get("revenueGrowth")), "earnings_growth": _n(fn.get("earningsGrowth"))},
        "analysts": {
            "mean_target": tgt,
            "upside": (tgt / price - 1) if tgt and price else None,
            "key": fn.get("recommendationKey"),
            "count": _n(fn.get("numberOfAnalystOpinions")),
            "counts": c["reco"],
        },
    }
    pt = peer_table(peers)
    note["valuation"] = {
        "metrics": me,
        "vs_peers": _vs_peers(me, pt),
        "peers": pt,
        "peer_basis": "Same-sector stocks from this app's tracked lists (not a formal industry peer group)." if pt else None,
    }
    note["flags"] = _flags(note)
    note["score"] = _score(note)
    return note


def facts(n: dict) -> dict:
    """Compact, pre-formatted facts for the language model. It may only restate these."""
    f2 = lambda x, d=2: None if _n(x) is None else round(x, d)  # noqa: E731
    qs = n["results"]["quarters"]
    return {
        "company": n["name"],
        "symbol": n["symbol"],
        "currency": n["currency"],
        "sector": n["business"]["sector"],
        "industry": n["business"]["industry"],
        "business_summary": n["business"]["summary"],
        "price": f2(n["market"]["price"]),
        "market_cap": big(n["market"]["market_cap"], n["currency"]),
        "revenue_yoy_pct": f2(n["results"]["yoy"].get("revenue") and n["results"]["yoy"]["revenue"] * 100, 1),
        "net_income_yoy_pct": f2(n["results"]["yoy"].get("net_income") and n["results"]["yoy"]["net_income"] * 100, 1),
        "latest_quarter": qs[-1]["date"] if qs else None,
        "operating_margin_pct": f2(n["quality"]["op_margin"] and n["quality"]["op_margin"] * 100, 1),
        "net_margin_pct": f2(n["quality"]["net_margin"] and n["quality"]["net_margin"] * 100, 1),
        "roe_pct": f2(n["quality"]["roe"] and n["quality"]["roe"] * 100, 1),
        "debt_to_equity_pct": f2(n["health"]["debt_to_equity"], 0),
        "current_ratio": f2(n["health"]["current_ratio"]),
        "pe": f2(n["valuation"]["metrics"]["pe"], 1),
        "forward_pe": f2(n["valuation"]["metrics"]["forward_pe"], 1),
        "pe_peer_median": f2(next((x["peer_median"] for x in n["valuation"]["vs_peers"] if x["key"] == "pe"), None), 1),
        "analyst_mean_target": f2(n["analysts"]["mean_target"]),
        "analyst_count": n["analysts"]["count"],
        "score_out_of_100": n["score"]["total"],
        "strengths": [f"{x['title']}: {x['detail']}" for x in n["flags"] if x["tone"] == "good"],
        "weaknesses": [f"{x['title']}: {x['detail']}" for x in n["flags"] if x["tone"] == "bad"],
    }
