"""Data collection: S&P 500 list, prices, fundamentals, SEC filings, insiders, news, earnings, FX.

Every function degrades gracefully: on failure it logs and returns empty data, so one dead
source never stops the daily report.
"""
import io
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime

import pandas as pd

from .common import STATE, http_get, load_json, log, save_json, yf_symbol

SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
SP500_WIKI = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"


# ---------------------------------------------------------------- universe
def sp500():
    """Return DataFrame with columns ticker, name, sector, industry."""
    cache = STATE / "sp500.json"
    df = None
    r = http_get(SP500_CSV)
    if r is not None and r.ok:
        try:
            raw = pd.read_csv(io.StringIO(r.text))
            df = pd.DataFrame({
                "ticker": raw["Symbol"].astype(str).str.upper(),
                "name": raw["Security"],
                "sector": raw.get("GICS Sector", raw.get("Sector")),
                "industry": raw.get("GICS Sub-Industry", raw.get("Sub-Industry")),
            })
        except Exception as e:  # noqa: BLE001
            log("S&P CSV parse failed:", e)
    if df is None or len(df) < 400:
        try:
            r = http_get(SP500_WIKI)
            raw = pd.read_html(io.StringIO(r.text))[0]
            df = pd.DataFrame({"ticker": raw["Symbol"].astype(str).str.upper(), "name": raw["Security"],
                               "sector": raw["GICS Sector"], "industry": raw["GICS Sub-Industry"]})
        except Exception as e:  # noqa: BLE001
            log("S&P Wikipedia fallback failed:", e)
    if df is not None and len(df) >= 400:
        save_json(cache, df.to_dict("records"))
        return df
    old = load_json(cache)
    if old:
        log("Using cached S&P 500 list")
        return pd.DataFrame(old)
    raise RuntimeError("Could not load the S&P 500 list")


# ---------------------------------------------------------------- prices
def download_prices(tickers, period="1y", interval="1d"):
    """Return dict ticker -> DataFrame(Open, High, Low, Close, Volume)."""
    import yfinance as yf
    out = {}
    syms = sorted({yf_symbol(t) for t in tickers})
    back = {yf_symbol(t): t for t in tickers}
    for i in range(0, len(syms), 100):
        chunk = syms[i:i + 100]
        for attempt in range(3):
            try:
                data = yf.download(chunk, period=period, interval=interval, group_by="ticker",
                                   auto_adjust=True, threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log("yfinance download error", e)
                data = None
                time.sleep(5 * (attempt + 1))
        if data is None or data.empty:
            continue
        for s in chunk:
            try:
                d = data[s] if isinstance(data.columns, pd.MultiIndex) else data
                d = d.dropna(subset=["Close"])
                if len(d):
                    out[back.get(s, s)] = d
            except KeyError:
                pass
    missing = [t for t in tickers if t not in out]
    if missing:
        log(f"Prices missing for {len(missing)} tickers, trying Stooq:", missing[:15])
        for t in missing[:60]:
            d = _stooq(t)
            if d is not None:
                out[t] = d
    return out


def _stooq(ticker):
    r = http_get(f"https://stooq.com/q/d/l/?s={ticker.lower().replace('.', '-')}.us&i=d")
    if r is None or not r.ok or "Date" not in r.text[:50]:
        return None
    try:
        d = pd.read_csv(io.StringIO(r.text), parse_dates=["Date"], index_col="Date")
        return d.tail(260)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- fundamentals
FUND_FIELDS = ["trailingPE", "forwardPE", "priceToBook", "pegRatio", "trailingPegRatio", "enterpriseToEbitda",
               "revenueGrowth", "earningsGrowth", "profitMargins", "operatingMargins", "returnOnEquity",
               "debtToEquity", "currentRatio", "freeCashflow", "marketCap", "dividendYield", "dividendRate",
               "payoutRatio", "fiveYearAvgDividendYield", "recommendationMean", "numberOfAnalystOpinions",
               "targetMeanPrice", "beta", "sector", "industry", "longName", "earningsTimestamp",
               "exDividendDate", "shortPercentOfFloat"]


def fetch_fundamentals(tickers, refresh_n=120, must=()):
    """Cached yfinance fundamentals. Refreshes the `refresh_n` stalest tickers plus all of `must`."""
    import yfinance as yf
    path = STATE / "fundamentals.json"
    cache = load_json(path, {})
    stale = sorted(tickers, key=lambda t: cache.get(t, {}).get("_ts", ""))
    todo = list(dict.fromkeys(list(must) + stale[:refresh_n]))
    ok = 0
    for t in todo:
        try:
            info = yf.Ticker(yf_symbol(t)).info or {}
        except Exception as e:  # noqa: BLE001
            log("info failed", t, str(e)[:80])
            info = {}
        if info.get("marketCap") or info.get("trailingPE") or info.get("longName"):
            rec = {k: info.get(k) for k in FUND_FIELDS}
            # yfinance has returned dividendYield both as 0.012 and as 1.2; store as percent.
            dy = rec.get("dividendYield")
            if dy is not None and dy < 0.3:
                rec["dividendYield"] = dy * 100
            rec["_ts"] = datetime.utcnow().isoformat(timespec="seconds")
            cache[t] = rec
            ok += 1
        time.sleep(0.25)
    save_json(path, cache)
    log(f"Fundamentals refreshed {ok}/{len(todo)}; cached {len(cache)}")
    return cache


# ---------------------------------------------------------------- SEC
def sec_ticker_map():
    path = STATE / "sec_tickers.json"
    cached = load_json(path)
    if cached and cached.get("_date") == date.today().isoformat():
        return cached["map"]
    r = http_get("https://www.sec.gov/files/company_tickers.json", sec=True)
    if r is not None and r.ok:
        m = {v["ticker"].upper(): int(v["cik_str"]) for v in r.json().values()}
        save_json(path, {"_date": date.today().isoformat(), "map": m})
        return m
    return (cached or {}).get("map", {})


def business_days_between(start, end):
    d = start
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def sec_daily_filings(days, ciks):
    """Filings from EDGAR daily master index for the given dates, limited to `ciks` (int -> ticker)."""
    forms_keep = {"8-K", "8-K/A", "10-K", "10-Q", "4", "SC 13D", "SC 13G", "SC 13D/A", "6-K", "20-F",
                  "SCHEDULE 13D", "SCHEDULE 13G", "DEF 14A"}
    rows = []
    for d in days:
        q = (d.month - 1) // 3 + 1
        url = f"https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{q}/master.{d:%Y%m%d}.idx"
        r = http_get(url, sec=True)
        if r is None or r.status_code != 200:
            continue
        for line in r.text.splitlines():
            parts = line.split("|")
            if len(parts) != 5 or not parts[0].isdigit():
                continue
            cik, company, form, filed, fname = parts
            cik = int(cik)
            if cik in ciks and form in forms_keep:
                acc = fname.rsplit("/", 1)[-1].replace(".txt", "")
                rows.append({"ticker": ciks[cik], "cik": cik, "company": company, "form": form,
                             "filed": filed, "accession": acc,
                             "url": f"https://www.sec.gov/Archives/{fname}"})
    # Form 4 shows up once per party; keep one row per accession+ticker
    seen, out = set(), []
    for r_ in rows:
        k = (r_["accession"], r_["ticker"])
        if k not in seen:
            seen.add(k)
            out.append(r_)
    return out


def filing_folder(cik, accession):
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"


ITEM_NAMES = {
    "1.01": "acord important semnat", "1.02": "acord important reziliat", "1.03": "faliment",
    "2.01": "achiziție/vânzare de active", "2.02": "rezultate financiare", "2.03": "datorie nouă",
    "2.05": "restructurare/costuri de ieșire", "2.06": "depreciere de active", "3.01": "risc de delistare",
    "3.02": "emisiune de acțiuni", "4.01": "schimbare auditor", "4.02": "rapoarte anterioare nesigure",
    "5.02": "schimbare în conducere", "5.03": "modificare statut", "5.07": "vot acționari",
    "7.01": "comunicare către investitori", "8.01": "alte evenimente", "9.01": "anexe financiare",
}


def eightk_items(cik, accession):
    r = http_get(f"{filing_folder(cik, accession)}/{accession}-index-headers.html", sec=True)
    if r is None or not r.ok:
        return []
    return sorted(set(re.findall(r"ITEM INFORMATION:\s*([^\n<]+)", r.text)))


def item_codes(items_text):
    codes = []
    for t in items_text:
        m = re.search(r"(\d\.\d\d)", t)
        if m:
            codes.append(m.group(1))
    if not codes:  # header text form, e.g. "Results of Operations and Financial Condition"
        for t in items_text:
            if "Results of Operations" in t:
                codes.append("2.02")
            elif "Departure of Directors" in t:
                codes.append("5.02")
    return sorted(set(codes))


def press_release_text(cik, accession, max_chars=18000):
    """Text of EX-99.1 (earnings press release) of an 8-K."""
    r = http_get(f"{filing_folder(cik, accession)}/index.json", sec=True)
    if r is None or not r.ok:
        return ""
    files = [f["name"] for f in r.json().get("directory", {}).get("item", [])]
    cand = [f for f in files if re.search(r"ex-?99", f, re.I) and f.lower().endswith((".htm", ".html", ".txt"))]
    if not cand:
        return ""
    r = http_get(f"{filing_folder(cik, accession)}/{sorted(cand)[0]}", sec=True)
    if r is None or not r.ok:
        return ""
    txt = re.sub(r"<[^>]+>", " ", r.text)
    txt = re.sub(r"&nbsp;|&#160;", " ", txt)
    txt = re.sub(r"&amp;", "&", txt)
    txt = re.sub(r"\s+", " ", txt)
    return txt[:max_chars]


def parse_form4(text):
    """Parse Form 4 XML text -> dict with owner, title, and open-market transactions."""
    m = re.search(r"<ownershipDocument>.*?</ownershipDocument>", text, re.S)
    if not m:
        return None
    try:
        root = ET.fromstring(m.group(0))
    except ET.ParseError:
        return None

    def g(node, path):
        el = node.find(path)
        return el.text.strip() if el is not None and el.text else None

    owner = g(root, "reportingOwner/reportingOwnerId/rptOwnerName") or "?"
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    title = ""
    if rel is not None:
        title = g(rel, "officerTitle") or ("Director" if g(rel, "isDirector") in ("1", "true") else "")
        if not title and g(rel, "isTenPercentOwner") in ("1", "true"):
            title = "acționar >10%"
    tx = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = g(t, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        try:
            sh = float(g(t, "transactionAmounts/transactionShares/value") or 0)
            px = float(g(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        plan = "10b5-1" in text  # pre-planned sale
        tx.append({"code": code, "shares": sh, "price": px, "value": sh * px, "planned": plan})
    return {"ticker": (g(root, "issuer/issuerTradingSymbol") or "").upper(), "owner": owner,
            "title": title, "tx": tx}


def insider_trades(filings, limit=250):
    """Fetch Form 4 filings and aggregate open-market buys/sells per ticker."""
    out = []
    f4 = [f for f in filings if f["form"] == "4"][:limit]
    for f in f4:
        r = http_get(f["url"], sec=True)
        if r is None or not r.ok:
            continue
        p = parse_form4(r.text)
        if not p or not p["tx"]:
            continue
        for t in p["tx"]:
            out.append({"ticker": f["ticker"], "owner": p["owner"].title(), "title": p["title"],
                        "type": "cumpărare" if t["code"] == "P" else "vânzare", "shares": t["shares"],
                        "price": t["price"], "value": t["value"], "planned": t["planned"],
                        "filed": f["filed"], "url": f["url"]})
    return out


# ---------------------------------------------------------------- news
def news(ticker, hours=48, n=6):
    items = []
    r = http_get(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={yf_symbol(ticker)}&region=US&lang=en-US")
    if r is not None and r.ok and "<item>" in r.text:
        items = _rss(r.text)
    if len(items) < 2:
        r = http_get(f"https://news.google.com/rss/search?q={ticker}+stock+when:2d&hl=en-US&gl=US&ceid=US:en")
        if r is not None and r.ok:
            items += _rss(r.text)
    cutoff = datetime.utcnow().timestamp() - hours * 3600
    seen, out = set(), []
    for it in sorted(items, key=lambda x: -x["ts"]):
        key = it["title"][:60].lower()
        if it["ts"] >= cutoff and key not in seen:
            seen.add(key)
            out.append(it)
    return out[:n]


def _rss(text):
    out = []
    try:
        root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ET.ParseError:
        return out
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src = it.findtext("source") or ""
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
        except (TypeError, ValueError):
            ts = 0
        if title:
            out.append({"title": title, "link": link, "source": src.strip(), "ts": ts})
    return out


# ---------------------------------------------------------------- earnings calendar
def earnings_calendar(tickers, days=7):
    tickers = set(tickers)
    out = []
    today = date.today()
    for i in range(days + 1):
        d = today + timedelta(days=i)
        if d.weekday() >= 5:
            continue
        r = http_get(f"https://api.nasdaq.com/api/calendar/earnings?date={d.isoformat()}",
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                              "Accept": "application/json, text/plain, */*",
                              "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"})
        if r is None or not r.ok:
            continue
        try:
            rows = (r.json().get("data") or {}).get("rows") or []
        except ValueError:
            rows = []
        for row in rows:
            sym = (row.get("symbol") or "").upper()
            if sym in tickers:
                out.append({"date": d.isoformat(), "ticker": sym, "time": row.get("time", ""),
                            "eps_forecast": row.get("epsForecast", ""), "last_year_eps": row.get("lastYearEPS", "")})
    return out


# ---------------------------------------------------------------- FX
def usd_ron():
    r = http_get("https://www.bnr.ro/nbrfxrates.xml")
    if r is not None and r.ok:
        m = re.search(r'<Rate currency="USD"[^>]*>([\d.]+)</Rate>', r.text)
        d = re.search(r'<Cube date="([\d-]+)"', r.text)
        if m:
            return {"rate": float(m.group(1)), "date": d.group(1) if d else "", "source": "BNR"}
    r = http_get("https://api.frankfurter.app/latest?from=USD&to=RON")
    if r is not None and r.ok:
        j = r.json()
        return {"rate": j["rates"]["RON"], "date": j.get("date", ""), "source": "BCE"}
    return {"rate": None, "date": "", "source": ""}
