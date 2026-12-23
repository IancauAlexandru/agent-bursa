"""Technical indicators, sector-relative scoring, portfolio health and the recommendation journal."""
import csv
from datetime import date, datetime

import numpy as np
import pandas as pd

from .common import STATE, log

# ---------------------------------------------------------------- technicals


def rsi(close, n=14):
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def technicals(df):
    c = df["Close"].astype(float)
    if len(c) < 30:
        return None
    last = float(c.iloc[-1])

    def ret(n):
        return (last / float(c.iloc[-n - 1]) - 1) * 100 if len(c) > n else np.nan

    sma50 = c.rolling(50).mean().iloc[-1] if len(c) >= 50 else np.nan
    sma200 = c.rolling(200).mean().iloc[-1] if len(c) >= 200 else np.nan
    hi, lo = float(c.max()), float(c.min())
    vol = df["Volume"].astype(float) if "Volume" in df else None
    vol_ratio = float(vol.iloc[-1] / vol.iloc[-21:-1].mean()) if vol is not None and len(vol) > 21 and vol.iloc[-21:-1].mean() else np.nan
    return {
        "price": last, "date": str(c.index[-1])[:10],
        "chg_1d": ret(1), "chg_5d": ret(5), "chg_1m": ret(21), "chg_3m": ret(63), "chg_6m": ret(126),
        "chg_12m": ret(min(len(c) - 1, 250)),
        "sma50": float(sma50), "sma200": float(sma200),
        "above_sma50": bool(last > sma50) if sma50 == sma50 else None,
        "above_sma200": bool(last > sma200) if sma200 == sma200 else None,
        "rsi14": float(rsi(c).iloc[-1]),
        "from_52w_high": (last / hi - 1) * 100, "from_52w_low": (last / lo - 1) * 100,
        "vol_ratio": vol_ratio,
        "volatility_3m": float(c.pct_change().iloc[-63:].std() * np.sqrt(252) * 100),
    }


# ---------------------------------------------------------------- scoring

def _pct_rank(s, higher_better=True):
    """Percentile 0..100 within the series, NaN stays NaN."""
    r = s.rank(pct=True, ascending=higher_better) * 100
    return r


def _sector_rank(df, col, higher_better=True):
    """Percentile of `col` within the company's sector (falls back to universe if sector too small)."""
    out = pd.Series(np.nan, index=df.index)
    for sec, g in df.groupby("sector"):
        vals = g[col]
        if vals.notna().sum() >= 5:
            out.loc[g.index] = _pct_rank(vals, higher_better)
    uni = _pct_rank(df[col], higher_better)
    return out.fillna(uni)


def _avg(*series):
    return pd.concat(series, axis=1).mean(axis=1, skipna=True)


SECTOR_RO = {
    "Information Technology": "Tehnologie", "Technology": "Tehnologie", "Health Care": "Sănătate",
    "Healthcare": "Sănătate", "Financials": "Financiar", "Financial Services": "Financiar",
    "Consumer Discretionary": "Consum ciclic", "Consumer Cyclical": "Consum ciclic",
    "Consumer Staples": "Consum de bază", "Consumer Defensive": "Consum de bază", "Energy": "Energie",
    "Industrials": "Industrie", "Materials": "Materiale", "Basic Materials": "Materiale",
    "Utilities": "Utilități", "Real Estate": "Imobiliare", "Communication Services": "Comunicații",
}


def score_universe(tech, fund, meta):
    """Build one table with technicals + fundamentals + scores (0..100) per ticker."""
    rows = []
    for t, tv in tech.items():
        f = fund.get(t, {})
        m = meta.get(t, {})
        rows.append({"ticker": t, "name": m.get("name") or f.get("longName") or t,
                     "sector": SECTOR_RO.get(m.get("sector") or f.get("sector"), m.get("sector") or f.get("sector") or "Altele"), **tv,
                     **{k: f.get(k) for k in ("trailingPE", "forwardPE", "pegRatio", "trailingPegRatio",
                                              "enterpriseToEbitda", "revenueGrowth", "earningsGrowth", "earningsQuarterlyGrowth",
                                              "profitMargins", "operatingMargins", "returnOnEquity",
                                              "debtToEquity", "freeCashflow", "marketCap", "dividendYield",
                                              "dividendRate", "payoutRatio", "recommendationMean",
                                              "targetMeanPrice", "numberOfAnalystOpinions", "beta",
                                              "shortPercentOfFloat")}})
    df = pd.DataFrame(rows).set_index("ticker")
    num = [c for c in df.columns if c not in ("name", "sector", "date", "above_sma50", "above_sma200")]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce")

    # Yahoo often leaves earningsGrowth empty; fall back to the latest quarter's year-on-year growth.
    df["earningsGrowth"] = df["earningsGrowth"].fillna(df["earningsQuarterlyGrowth"])
    # Dividend yield in %, from the annual dividend and today's price (Yahoo's own field changed units).
    df["dividendYield"] = (df["dividendRate"].fillna(0) / df["price"] * 100).where(df["price"] > 0).round(2)
    pe = df["forwardPE"].where(df["forwardPE"] > 0).fillna(df["trailingPE"].where(df["trailingPE"] > 0))
    df["pe_used"] = pe
    df["fcf_yield"] = (df["freeCashflow"] / df["marketCap"] * 100).where(df["marketCap"] > 0)
    df["upside_analysts"] = (df["targetMeanPrice"] / df["price"] - 1) * 100

    # Value: cheaper than sector peers
    value = _avg(_sector_rank(df, "pe_used", False), _sector_rank(df, "fcf_yield", True),
                 _sector_rank(df, "enterpriseToEbitda", False))
    # Growth
    growth = _avg(_sector_rank(df, "revenueGrowth"), _sector_rank(df, "earningsGrowth"))
    # Quality: margins, ROE, low leverage
    quality = _avg(_sector_rank(df, "profitMargins"), _sector_rank(df, "returnOnEquity"),
                   _sector_rank(df, "debtToEquity", False))
    # Momentum / swing setup: trend up, 3-6m strength, RSI not overbought
    trend = (df["above_sma50"].astype(float) * 50 + df["above_sma200"].astype(float) * 50)
    rsi_fit = (100 - (df["rsi14"] - 50).abs() * 3).clip(0, 100)  # best near 50 (pullback in uptrend)
    momentum = _avg(_pct_rank(df["chg_3m"]), _pct_rank(df["chg_6m"]), trend, rsi_fit)
    # Dividend: yield vs universe, safe payout, quality
    payout_ok = (100 - (df["payoutRatio"].fillna(1) * 100 - 60).clip(lower=0) * 2).clip(0, 100)
    div = _avg(_pct_rank(df["dividendYield"]), payout_ok, quality).where(df["dividendYield"].fillna(0) >= 2)

    df["s_value"], df["s_growth"], df["s_quality"] = value.round(0), growth.round(0), quality.round(0)
    df["s_momentum"] = momentum.round(0)
    df["s_long"] = _avg(value, value, growth, quality).round(0)  # value counts twice: margin of safety
    df["s_swing"] = (momentum * 0.7 + _avg(quality, growth).fillna(50) * 0.3).round(0)
    df["s_dividend"] = div.round(0)
    df["s_total"] = _avg(df["s_long"], df["s_swing"], df["s_dividend"]).round(0)
    df["has_fund"] = df["pe_used"].notna() | df["revenueGrowth"].notna()
    return df


def sector_medians(df):
    cols = ["pe_used", "revenueGrowth", "profitMargins", "debtToEquity", "dividendYield", "chg_3m"]
    return df.groupby("sector")[cols].median().round(3)


def shortlist(df, portfolio_tickers, n_long=8, n_swing=8, n_div=6, extra=()):
    picks = []
    ok = df[df["has_fund"]]
    liquid = ok[ok["marketCap"].fillna(0) > 5e9]
    picks += list(liquid.sort_values("s_long", ascending=False).head(n_long).index)
    sw = df[(df["above_sma200"] == True) & (df["rsi14"].between(35, 68))]  # noqa: E712
    picks += list(sw.sort_values("s_swing", ascending=False).head(n_swing).index)
    picks += list(df.dropna(subset=["s_dividend"]).sort_values("s_dividend", ascending=False).head(n_div).index)
    return list(dict.fromkeys(list(portfolio_tickers) + list(extra) + picks))


# ---------------------------------------------------------------- portfolio

def portfolio_health(pf, df, fx, cfg):
    rows, total = [], 0.0
    for p in pf.get("positions", []):
        t = p["ticker"].upper()
        price = df.loc[t, "price"] if t in df.index else np.nan
        value = price * p["shares"]
        total += 0 if value != value else value
        rows.append({"ticker": t, "shares": p["shares"], "avg": p["avg_price"], "price": price,
                     "value": value, "pl_pct": (price / p["avg_price"] - 1) * 100 if p["avg_price"] else np.nan,
                     "pl_usd": (price - p["avg_price"]) * p["shares"],
                     "sector": df.loc[t, "sector"] if t in df.index else "?",
                     "chg_1d": df.loc[t, "chg_1d"] if t in df.index else np.nan,
                     "above_sma200": df.loc[t, "above_sma200"] if t in df.index else None,
                     "dividendRate": df.loc[t, "dividendRate"] if t in df.index else np.nan})
    cash = float(pf.get("cash_usd") or 0)
    total_all = total + cash
    flags, sectors = [], {}
    for r in rows:
        r["weight"] = r["value"] / total_all * 100 if total_all else np.nan
        sectors[r["sector"]] = sectors.get(r["sector"], 0) + (r["weight"] if r["weight"] == r["weight"] else 0)
        why = []
        cap = cfg.get("max_position_pct", 15)
        r["trim_shares_to_cap"] = 0
        if r["weight"] > cap and r["price"] == r["price"] and r["price"] > 0:
            r["trim_shares_to_cap"] = int(np.ceil((r["value"] - cap / 100 * total_all) / r["price"]))
            why.append(f"{r['weight']:.1f}% din portofoliu, peste limita de {cap}% "
                       f"(vinde ~{r['trim_shares_to_cap']} acțiuni ca să revii la {cap}%)")
        if r["pl_pct"] <= cfg.get("stop_loss_pct", -15):
            why.append(f"{r['pl_pct']:.1f}% față de prețul mediu (pragul tău e {cfg.get('stop_loss_pct', -15)}%): "
                       f"verifică dacă motivul pentru care ai cumpărat mai e valabil")
        if r["pl_pct"] >= cfg.get("take_profit_pct", 40):
            why.append(f"câștig de {r['pl_pct']:.0f}%, poți securiza o parte din profit")
        if r["above_sma200"] is False:
            why.append("sub media pe 200 de zile (semnal tehnic, contează mai ales pentru swing)")
        if why:
            flags.append(f"{r['ticker']}: " + "; ".join(why))
    for s, w in sectors.items():
        if w > cfg.get("max_sector_pct", 35):
            flags.append(f"Sectorul {s}: {w:.1f}% din portofoliu, peste limita de {cfg.get('max_sector_pct', 35)}%")
    pl_total = sum(r["pl_usd"] for r in rows if r["pl_usd"] == r["pl_usd"])
    div_income = sum((r["dividendRate"] or 0) * r["shares"] for r in rows if r["dividendRate"] == r["dividendRate"])
    tax = cfg.get("tax", {})
    rate = fx.get("rate")
    year = str(date.today().year)
    realized = sum((float(t["sell_price"]) - float(t["avg_price"])) * float(t["shares"])
                   for t in pf.get("realized", []) if str(t.get("date", "")).startswith(year))
    return {
        "rows": rows, "total_usd": total_all, "cash": cash, "total_ron": total_all * rate if rate else None,
        "pl_usd": pl_total, "sectors": dict(sorted(sectors.items(), key=lambda x: -x[1])), "flags": flags,
        "div_income_usd": div_income, "realized_usd": realized, "realized_year": year,
        "realized_tax_usd": max(realized, 0) * tax.get("capital_gains_pct", 16) / 100,
        "tax_if_sold_all_usd": max(pl_total, 0) * tax.get("capital_gains_pct", 16) / 100,
        "div_tax_ro_extra_usd": div_income * max(tax.get("dividend_ro_pct", 16) - tax.get("us_withholding_pct", 10), 0) / 100,
    }


# ---------------------------------------------------------------- journal

JOURNAL = STATE / "journal.csv"
J_COLS = ["rec_date", "ticker", "action", "style", "price_at_rec", "target", "stop", "spy_at_rec",
          "rationale", "price_now", "return_pct", "spy_return_pct", "status", "closed_date"]


def journal_load():
    if not JOURNAL.exists():
        return []
    with open(JOURNAL, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def journal_save(rows):
    with open(JOURNAL, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=J_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def journal_update(rows, prices, spy):
    """Mark-to-market open recommendations; close them on target/stop or after 90 days."""
    today = date.today()
    for r in rows:
        if r.get("status") != "deschisă":
            continue
        p = prices.get(r["ticker"])
        p0 = _f(r["price_at_rec"])
        if p is None or not p0:
            continue
        r["price_now"] = round(p, 2)
        sign = -1 if r["action"] in ("VINDE", "REDUCE") else 1
        r["return_pct"] = round(sign * (p / p0 - 1) * 100, 2)
        s0 = _f(r.get("spy_at_rec"))
        if s0 and spy:
            r["spy_return_pct"] = round(sign * (spy / s0 - 1) * 100, 2)
        tgt, stp = _f(r.get("target")), _f(r.get("stop"))
        age = (today - date.fromisoformat(r["rec_date"])).days
        if sign == 1 and tgt and p >= tgt:
            r["status"], r["closed_date"] = "țintă atinsă", today.isoformat()
        elif sign == 1 and stp and p <= stp:
            r["status"], r["closed_date"] = "stop atins", today.isoformat()
        elif age >= 90:
            r["status"], r["closed_date"] = "închisă (90 zile)", today.isoformat()
    return rows


def journal_add(rows, recs, prices, spy):
    today = date.today().isoformat()
    recent = {(r["ticker"], r["action"]) for r in rows if r.get("status") == "deschisă"}
    added = 0
    for rec in recs:
        t, a = rec.get("ticker", "").upper(), rec.get("action", "").upper()
        if not t or a not in ("CUMPĂRĂ", "ÎNTĂREȘTE", "REDUCE", "VINDE") or (t, a) in recent or t not in prices:
            continue
        rows.append({"rec_date": today, "ticker": t, "action": a, "style": rec.get("style", ""),
                     "price_at_rec": round(prices[t], 2), "target": rec.get("target") or "",
                     "stop": rec.get("stop") or "", "spy_at_rec": round(spy, 2) if spy else "",
                     "rationale": (rec.get("reason") or "")[:300], "price_now": round(prices[t], 2),
                     "return_pct": 0, "spy_return_pct": 0, "status": "deschisă", "closed_date": ""})
        added += 1
    log(f"Journal: {added} new recommendations")
    return rows


def journal_stats(rows):
    evald = [r for r in rows if _f(r.get("return_pct")) is not None and r["rec_date"] != date.today().isoformat()]
    if not evald:
        return None
    rets = [_f(r["return_pct"]) for r in evald]
    excess = [_f(r["return_pct"]) - (_f(r.get("spy_return_pct")) or 0) for r in evald]
    best = max(evald, key=lambda r: _f(r["return_pct"]))
    worst = min(evald, key=lambda r: _f(r["return_pct"]))
    return {"n": len(evald), "open": sum(r["status"] == "deschisă" for r in rows),
            "win_rate": sum(x > 0 for x in rets) / len(rets) * 100, "avg_ret": float(np.mean(rets)),
            "avg_excess": float(np.mean(excess)),
            "best": f"{best['ticker']} {float(best['return_pct']):+.1f}%",
            "worst": f"{worst['ticker']} {float(worst['return_pct']):+.1f}%",
            "since": min(r["rec_date"] for r in rows)}


def today_str():
    return datetime.now().strftime("%Y-%m-%d")
