"""Offline smoke test: fake market data, real scoring/rendering/journal logic. Run: python -m tests.test_offline"""
import os, shutil, tempfile
import numpy as np, pandas as pd

import agent.common as C
tmp = tempfile.mkdtemp()
C.STATE = __import__("pathlib").Path(tmp)
import agent.analysis as A
A.STATE = C.STATE; A.JOURNAL = C.STATE / "journal.csv"
import agent.data as D
import daily_report as R
R.STATE = C.STATE; R.LAST = C.STATE / "last_report.json"

rng = np.random.default_rng(1)
sectors = ["Information Technology", "Energy", "Consumer Staples", "Financials", "Health Care"]
tick = [f"T{i:03d}" for i in range(120)] + ["AMZN", "DVN", "MO", "MSFT", "NVDA", "PEP", "IBKR"]
sp = pd.DataFrame({"ticker": tick, "name": [t + " Inc" for t in tick],
                   "sector": [sectors[i % 5] for i in range(len(tick))], "industry": "x"})

def fake_prices(tickers, period="1y", interval="1d"):
    idx = pd.bdate_range(end="2026-12-18", periods=252)
    out = {}
    for t in tickers:
        c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, 252)))
        if t == "T005": c[-1] = c[-2] * 1.08
        out[t] = pd.DataFrame({"Close": c, "Volume": rng.integers(1e5, 1e6, 252)}, index=idx)
    return out

def fake_fund(tickers, refresh_n=0, must=()):
    return {t: {"trailingPE": float(rng.uniform(8, 40)), "forwardPE": float(rng.uniform(8, 35)),
                "revenueGrowth": float(rng.normal(.08, .1)), "earningsGrowth": float(rng.normal(.1, .2)),
                "profitMargins": float(rng.uniform(0, .4)), "returnOnEquity": float(rng.uniform(0, .5)),
                "debtToEquity": float(rng.uniform(0, 200)), "freeCashflow": 1e9, "marketCap": 5e10,
                "dividendYield": float(rng.choice([0, 1.5, 3, 5])), "dividendRate": 2.0, "payoutRatio": .5,
                "targetMeanPrice": 120.0, "enterpriseToEbitda": 12.0, "recommendationMean": 1.3, "numberOfAnalystOpinions": 16} for t in tickers}

D.sp500 = lambda: sp
D.download_prices = fake_prices
D.fetch_fundamentals = fake_fund
D.sec_ticker_map = lambda: {"MSFT": 789019, "T005": 5}
D.sec_daily_filings = lambda days, ciks: [
    {"ticker": "MSFT", "cik": 789019, "company": "MSFT", "form": "8-K", "filed": "2026-12-18", "accession": "0000789019-26-000001", "url": "https://sec.gov/x"},
    {"ticker": "MSFT", "cik": 789019, "company": "MSFT", "form": "4", "filed": "2026-12-18", "accession": "a2", "url": "https://sec.gov/y"}]
D.eightk_items = lambda cik, acc: ["Results of Operations and Financial Condition", "Financial Statements and Exhibits"]
D.press_release_text = lambda cik, acc: "Revenue grew 12%..."
D.insider_trades = lambda f, limit=250: [{"ticker": "MSFT", "owner": "Jane Doe", "title": "CFO", "type": "cumpărare", "shares": 100, "price": 400, "value": 40000, "planned": False, "filed": "2026-12-18", "url": "u"}]
D.news = lambda t, hours=48, n=6: [{"title": f"{t} beats <estimates> & raises guidance", "link": "https://x.com/a?b=1&c=2", "source": "", "ts": 0}]
D.earnings_calendar = lambda t, fund, days=7: [{"date": "2026-12-22", "ticker": "MSFT", "time": "după închidere"}]
D.usd_ron = lambda: {"rate": 4.35, "date": "2026-12-18", "source": "BNR"}

def fake_llm(system, prompt, max_tokens=8192):
    if "comunicat" in prompt:
        return {"titlu": "Trimestru peste așteptări", "cifre": ["Venituri +12%"], "ce_s_a_schimbat": "x", "ton_conducere": "optimist", "verdict": "pozitiv"}
    return {"rezumat": "Piața e stabilă.", "portofoliu": [{"ticker": "NVDA", "action": "REDUCE", "reason": "pondere mare", "target": None, "stop": 150}],
            "idei": [{"ticker": "T010", "style": "termen lung", "action": "CUMPĂRĂ", "entry": 100, "target": 130, "stop": 88, "allocation_pct": 5, "reason": "ieftină", "risks": "ciclic"}],
            "sentiment": [{"ticker": "MSFT", "score": 1, "why": "rezultate bune"}], "atentie": ["Fed azi"]}
R.llm.ask_json = fake_llm
os.environ["FORCE"] = "1"
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"): os.environ.pop(k, None)
R.main()
print("JOURNAL:", open(C.STATE / "journal.csv").read())
# second run: journal update path
R.main()
print("OK, state in", tmp)
