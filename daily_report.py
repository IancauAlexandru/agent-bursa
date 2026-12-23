"""Daily pre-market report (08:00 Bucharest): scan S&P 500, score, analyse with AI, send to Telegram.

Run: python daily_report.py            (respects the 08:00 window and sends once per day)
     FORCE=1 python daily_report.py    (run now, e.g. for a test)
"""
import json
import os
import sys
import traceback
from datetime import date, datetime, timedelta

import numpy as np

from agent import analysis as A
from agent import data as D
from agent import llm, telegram
from agent.common import secrets_status, STATE, TZ_NY, TZ_RO, esc, fnum, load_json, log, portfolio, save_json, settings

LAST = STATE / "last_report.json"
DAYS_RO = ["Luni", "Marți", "Miercuri", "Joi", "Vineri", "Sâmbătă", "Duminică"]
MONTHS_RO = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august", "septembrie",
             "octombrie", "noiembrie", "decembrie"]


def should_run():
    if os.environ.get("FORCE") == "1":
        return True
    now = datetime.now(TZ_RO)
    if now.weekday() >= 5:
        log("Weekend: no report")
        return False
    if not (7 * 60 + 15 <= now.hour * 60 + now.minute <= 10 * 60):
        log(f"Outside the 08:00 window ({now:%H:%M} Bucharest): skipping")
        return False
    if (load_json(LAST, {}) or {}).get("date") == now.date().isoformat():
        log("Report already sent today")
        return False
    return True


def clean(v):
    if isinstance(v, float):
        return None if v != v else round(v, 2)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else round(float(v), 2)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def main():
    secrets_status()
    if not should_run():
        return
    cfg, pf = settings(), portfolio()
    held = [p["ticker"].upper() for p in pf.get("positions", [])]
    extra = [t.upper() for t in cfg.get("extra_watchlist", [])]
    now_ro = datetime.now(TZ_RO)
    errors = []

    # 1. Universe and prices
    sp = D.sp500()
    meta = {r["ticker"]: r for r in sp.to_dict("records")}
    universe = list(dict.fromkeys(list(sp["ticker"]) + held + extra))
    log(f"Universe: {len(universe)} tickers")
    prices = D.download_prices(universe + ["SPY"])
    tech = {t: v for t, d in prices.items() if t != "SPY" and (v := A.technicals(d))}
    spy = A.technicals(prices["SPY"]) if "SPY" in prices else None
    log(f"Technicals for {len(tech)} tickers")
    if len(tech) < 200:
        errors.append(f"prețuri doar pentru {len(tech)} companii")

    # 2. Fundamentals (rolling cache) and scores
    fund = D.fetch_fundamentals([t for t in universe if t in tech], cfg.get("fundamentals_refresh_per_day", 120),
                                must=held + extra)
    df = A.score_universe(tech, fund, meta)
    sl = A.shortlist(df, held, extra=extra)
    sl = [t for t in sl if t in df.index][:34]
    med = A.sector_medians(df)
    movers = df[df["chg_1d"].abs() >= cfg.get("alert_move_pct", 5)].sort_values("chg_1d")

    # 3. SEC filings since last report
    tmap = D.sec_ticker_map()
    ciks = {tmap[t.replace(".", "-")]: t for t in universe if t.replace(".", "-") in tmap}
    ciks.update({tmap[t]: t for t in universe if t in tmap})
    # The report runs ~01:00 New York time, so the newest complete EDGAR day is yesterday (US).
    last = (load_json(LAST, {}) or {}).get("us_date")
    us_end = datetime.now(TZ_NY).date() - timedelta(days=1)
    start = date.fromisoformat(last) + timedelta(days=1) if last else us_end - timedelta(days=3)
    start = max(start, us_end - timedelta(days=6))
    days = list(D.business_days_between(start, us_end)) or [us_end]
    filings = D.sec_daily_filings(days, ciks)
    if not ciks:
        errors.append("SEC EDGAR nu a răspuns (raportări și insideri lipsesc; vezi SEC_USER_AGENT în README)")
    log(f"SEC: {len(filings)} filings for {days}")
    focus = set(sl) | set(movers.index)
    eightk = []
    for f in [f for f in filings if f["form"].startswith("8-K") and f["ticker"] in focus][:30]:
        items = D.eightk_items(f["cik"], f["accession"])
        f["items"] = D.item_codes(items)
        eightk.append(f)
    # Insider trades: focus companies first, then the rest of the S&P (for cluster buying)
    f4 = sorted([f for f in filings if f["form"] == "4"], key=lambda f: f["ticker"] not in focus)
    trades = D.insider_trades(f4, limit=250)
    buys = {}
    for t in trades:
        if t["type"] == "cumpărare":
            b = buys.setdefault(t["ticker"], {"value": 0, "people": set()})
            b["value"] += t["value"]
            b["people"].add(f"{t['owner']} ({t['title']})" if t["title"] else t["owner"])
    hist_path = STATE / "insider_history.json"
    hist = load_json(hist_path, []) or []
    known = {(h["url"], h["owner"], round(h["value"])) for h in hist}
    for t in trades:
        if (t["url"], t["owner"], round(t["value"])) not in known:
            hist.append({k: t[k] for k in ("ticker", "owner", "title", "type", "value", "planned", "filed", "url")})
    cutoff90 = (date.today() - timedelta(days=90)).isoformat()
    hist = [h for h in hist if h["filed"] >= cutoff90]
    save_json(hist_path, hist)
    ins90 = {}
    for h in hist:
        k = "buys" if h["type"] == "cumpărare" else "sales_unplanned" if not h["planned"] else "sales_planned"
        ins90.setdefault(h["ticker"], {}).setdefault(k, 0)
        ins90[h["ticker"]][k] += round(h["value"])
    big_sells = [t for t in trades if t["type"] == "vânzare" and t["ticker"] in focus
                 and t["value"] >= cfg.get("big_insider_sale_usd", 1e6)]

    # 4. Quarterly results of portfolio companies (8-K item 2.02) summarised by AI
    results = []
    for f in [f for f in eightk if "2.02" in f.get("items", []) and f["ticker"] in held][:3]:
        txt = D.press_release_text(f["cik"], f["accession"])
        if txt:
            s = llm.ask_json(
                "Ești analist financiar. Răspunzi în română, concis, doar JSON.",
                "Rezumă comunicatul de rezultate de mai jos pentru un investitor. JSON: {\"titlu\": str, "
                "\"cifre\": [str] (venituri, profit/EPS, marje, ghidaj, comparat cu anul/trimestrul trecut), "
                "\"ce_s_a_schimbat\": str, \"ton_conducere\": str, \"verdict\": str}\n\n" + txt, 2048)
            if s:
                s["ticker"], s["url"] = f["ticker"], f["url"]
                results.append(s)

    # 5. News, earnings calendar, FX
    news = {t: D.news(t) for t in sl}
    cal = D.earnings_calendar(set(held) | set(sl) | set(extra) | set(df.index[df['marketCap'].fillna(0) > 2e11]), fund, days=7)
    fx = D.usd_ron()
    ph = A.portfolio_health(pf, df, fx, cfg)

    # 6. Journal
    pmap = {t: float(df.loc[t, "price"]) for t in df.index}
    spy_px = spy["price"] if spy else None
    jrows = A.journal_update(A.journal_load(), pmap, spy_px)
    jstats = A.journal_stats(jrows)

    # 7. AI analysis
    def row(t):
        r = df.loc[t]
        keys = ["name", "sector", "price", "chg_1d", "chg_5d", "chg_1m", "chg_3m", "chg_12m", "rsi14",
                "above_sma50", "above_sma200", "from_52w_high", "pe_used", "revenueGrowth", "earningsGrowth",
                "profitMargins", "returnOnEquity", "debtToEquity", "fcf_yield", "dividendYield", "payoutRatio",
                "upside_analysts", "recommendationMean", "numberOfAnalystOpinions", "targetMeanPrice", "beta", "s_value", "s_growth", "s_quality",
                "s_momentum", "s_long", "s_swing", "s_dividend"]
        d = {k: clean(r.get(k)) for k in keys}
        if r["sector"] in med.index:
            d["sector_median"] = {k: clean(v) for k, v in med.loc[r["sector"]].items()}
        d["news"] = [n["title"] for n in news.get(t, [])][:5]
        d["filings"] = [f"{f['form']} {' '.join(f.get('items', []))}".strip() for f in filings if f["ticker"] == t]
        if t in buys:
            d["insider_buys_usd"] = round(buys[t]["value"])
        d["insider_big_sales_usd"] = round(sum(x["value"] for x in big_sells if x["ticker"] == t)) or None
        if t in ins90:
            d["insider_90_zile_usd"] = ins90[t]
        d["earnings_next_7d"] = next((c["date"] for c in cal if c["ticker"] == t), None)
        d["held"] = t in held
        return d

    payload = {
        "data_raport": now_ro.strftime("%Y-%m-%d"),
        "profil": {"risc": cfg.get("risk_profile"), "stiluri": cfg.get("styles"),
                   "max_pozitie_pct": cfg.get("max_position_pct"), "tara": "România (investește în USD)"},
        "piata": {"SPY": {k: clean(spy.get(k)) for k in ("price", "chg_1d", "chg_5d", "chg_1m", "chg_3m", "rsi14",
                                                           "above_sma200")} if spy else None,
                  "sp500_peste_sma200_pct": clean(df["above_sma200"].mean() * 100),
                  "sectoare_3m_median": {s: clean(v) for s, v in med["chg_3m"].items()}},
        "portofoliu": [{k: clean(v) for k, v in r.items()} for r in ph["rows"]],
        "alerte_portofoliu": ph["flags"],
        "companii": {t: row(t) for t in sl},
        "miscari_mari": {t: clean(movers.loc[t, "chg_1d"]) for t in movers.index[:12]},
        "cumparari_insideri_sp500": {t: round(v["value"]) for t, v in sorted(buys.items(), key=lambda x: -x[1]["value"])[:8]},
        "jurnal": jstats,
    }
    system = (
        "Ești un analist de investiții prudent care scrie pentru o investitoare din România, cu toleranță medie la "
        "risc, care investește pe termen lung (fundamentale), swing (câteva săptămâni) și pentru dividende. "
        "Folosești DOAR datele primite; nu inventa cifre sau știri. Scorurile s_* sunt percentile 0-100 față de "
        "firmele din același sector (s_momentum față de tot S&P 500). Nicio poziție nu trebuie să depășească "
        "max_pozitie_pct din portofoliu. recommendationMean e consensul analiștilor (1 = cumpărare puternică, "
        "3 = păstrare, 5 = vânzare), upside_analysts = potențialul până la ținta lor medie, în %.\n"
        "REGULI pentru pozițiile deținute (portofoliu):\n"
        "- REDUCE doar dacă pondere > max_pozitie_pct (atunci spune câte acțiuni: trim_shares_to_cap) SAU dacă "
        "fundamentalele s-au înrăutățit clar (venituri/profit în scădere, dividend neacoperit, 8-K negativ, "
        "vânzări neplanificate mari ale insiderilor).\n"
        "- VINDE doar dacă teza de investiție e ruptă: fundamente în deteriorare ȘI trend negativ ȘI analiștii nu "
        "mai sunt pozitivi. Scăderea sub prețul mediu sau sub media pe 200 de zile NU e, singură, motiv de "
        "reducere sau vânzare pentru o poziție pe termen lung sau de dividende; menționeaz-o doar ca risc.\n"
        "- Cântărește explicit fundamentalele (creștere, marje, datorii, evaluare față de mediana sectorului), "
        "consensul analiștilor, cumpărările insiderilor pe 90 de zile și trendul. Dacă recomanzi altceva decât "
        "consensul analiștilor (ex. REDUCE la un titlu cu recommendationMean <= 2), explică de ce în reason.\n"
        "- ÎNTĂREȘTE doar dacă ponderea rămâne sub max_pozitie_pct după cumpărare.\n"
        "Fii concret și scurt. Răspunzi DOAR cu JSON valid, în limba română.")
    prompt = (
        "Analizează datele de azi și răspunde cu JSON în exact acest format:\n"
        '{"rezumat": "3-4 propoziții: starea pieței și ce contează azi pentru ea",\n'
        ' "portofoliu": [{"ticker": "", "action": "PĂSTREAZĂ|ÎNTĂREȘTE|REDUCE|VINDE", "reason": "max 30 cuvinte, cu argumentul principal", '
        '"target": număr sau null, "stop": număr sau null}],  (câte un rând pentru FIECARE poziție deținută)\n'
        ' "idei": [{"ticker": "", "style": "termen lung|swing|dividende", "action": "CUMPĂRĂ|URMĂREȘTE", '
        '"entry": număr, "target": număr, "stop": număr, "allocation_pct": număr, "reason": "max 35 cuvinte", '
        '"risks": "max 15 cuvinte"}],  (' + str(cfg.get("ideas_per_report", 6)) + " idei, doar companii NEdeținute, "
        "acoperă toate cele 3 stiluri)\n"
        ' "sentiment": [{"ticker": "", "score": -2..2, "why": "max 12 cuvinte"}],  (doar unde știrile/raportările '
        "spun ceva important)\n"
        ' "atentie": ["max 3 riscuri sau evenimente de urmărit azi"]}\n\nDATE:\n'
        + json.dumps(payload, ensure_ascii=False, default=str))
    ai = llm.ask_json(system, prompt) or {}
    if not ai:
        errors.append("analiza AI nu a fost disponibilă (vezi cheia Gemini)")

    recs = [{"ticker": i.get("ticker"), "action": i.get("action"), "style": i.get("style"), "target": i.get("target"),
             "stop": i.get("stop"), "reason": i.get("reason")} for i in ai.get("idei", []) if i.get("action") == "CUMPĂRĂ"]
    recs += [{"ticker": p.get("ticker"), "action": p.get("action"), "style": "portofoliu", "target": p.get("target"),
              "stop": p.get("stop"), "reason": p.get("reason")} for p in ai.get("portofoliu", [])
             if p.get("action") in ("ÎNTĂREȘTE", "REDUCE", "VINDE")]
    jrows = A.journal_add(jrows, recs, pmap, spy_px)
    A.journal_save(jrows)

    # 8. Render and send
    html = render(now_ro, cfg, df, spy, ph, ai, fx, movers, eightk, filings, buys, big_sells, cal, news, results,
                  jstats, held, errors)
    (STATE / "reports").mkdir(exist_ok=True)
    (STATE / "reports" / f"{now_ro:%Y-%m-%d}.html").write_text(html, encoding="utf-8")
    sent = telegram.send(html)
    save_json(LAST, {"date": now_ro.date().isoformat(), "us_date": us_end.isoformat(), "sent": sent,
                     "errors": errors})
    log("Done. Sent:", sent)


def analyst_line(r):
    try:
        m, n = float(r["recommendationMean"]), int(r["numberOfAnalystOpinions"])
    except (TypeError, ValueError, KeyError):
        return ""
    if m != m or n < 3:
        return ""
    label = ("cumpărare puternică" if m <= 1.5 else "cumpărare" if m <= 2.5 else "păstrare" if m <= 3.5
             else "vânzare")
    tgt = r.get("targetMeanPrice")
    up = r.get("upside_analysts")
    extra = f" · țintă {fnum(tgt, 0)} $ ({fnum(up, 0, True, True)})" if tgt == tgt and tgt else ""
    return f"Analiști: {label} ({n}){extra}"


def stars(s):
    try:
        s = float(s)
    except (TypeError, ValueError):
        return ""
    return f"{s:.0f}/100"


def render(now, cfg, df, spy, ph, ai, fx, movers, eightk, filings, buys, big_sells, cal, news, results, jstats,
           held, errors):
    L = []
    L.append(f"<b>📊 Raport bursă · {DAYS_RO[now.weekday()]}, {now.day} {MONTHS_RO[now.month - 1]}</b>")
    if spy:
        L.append(f"S&amp;P 500 (SPY): {fnum(spy['price'])} $ · ieri {fnum(spy['chg_1d'], 1, True, True)} · "
                 f"1 lună {fnum(spy['chg_1m'], 1, True, True)}")
    if ai.get("rezumat"):
        L += ["", "🧭 <b>Pe scurt</b>", esc(ai["rezumat"])]

    # Portfolio
    acts = {p.get("ticker", "").upper(): p for p in ai.get("portofoliu", [])}
    L += ["", "💼 <b>Portofoliul tău</b>"]
    ron = f" ≈ {fnum(ph['total_ron'], 0)} lei" if ph.get("total_ron") else ""
    L.append(f"Valoare: <b>{fnum(ph['total_usd'], 0)} $</b>{ron} · profit nerealizat {fnum(ph['pl_usd'], 0, sign=True)} $")
    icon = {"PĂSTREAZĂ": "⏸", "ÎNTĂREȘTE": "➕", "REDUCE": "➖", "VINDE": "🔻"}
    for r in sorted(ph["rows"], key=lambda r: -(r["value"] if r["value"] == r["value"] else 0)):
        a = acts.get(r["ticker"], {})
        L.append(f"<b>{r['ticker']}</b> {fnum(r['price'])} $ ({fnum(r['chg_1d'], 1, True, True)}) · "
                 f"P/L {fnum(r['pl_pct'], 1, True, True)} · {fnum(r['weight'], 1, True)} din portofoliu")
        if a:
            L.append(f"   {icon.get(a.get('action'), '•')} {esc(a.get('action'))}: {esc(a.get('reason'))}")
        if r["ticker"] in df.index:
            an = analyst_line(df.loc[r["ticker"]])
            if an:
                L.append(f"   <i>{an}</i>")
    if ph["flags"]:
        L += ["", "⚠️ <b>De verificat</b>"] + [f"• {esc(f)}" for f in ph["flags"]]
    top_sec = ", ".join(f"{esc(s)} {w:.0f}%" for s, w in list(ph["sectors"].items())[:4])
    L.append(f"Sectoare: {top_sec}")

    # Earnings releases
    for s in results:
        L += ["", f"🧾 <b>Rezultate {esc(s['ticker'])}: {esc(s.get('titlu', ''))}</b>"]
        L += [f"• {esc(c)}" for c in s.get("cifre", [])[:6]]
        for k, lbl in (("ce_s_a_schimbat", "Ce s-a schimbat"), ("ton_conducere", "Tonul conducerii"),
                       ("verdict", "Concluzie")):
            if s.get(k):
                L.append(f"<i>{lbl}:</i> {esc(s[k])}")
        L.append(f'<a href="{esc(s["url"])}">Raportarea SEC</a>')

    # Ideas
    if ai.get("idei"):
        L += ["", "💡 <b>Idei de investiții</b>"]
        for i in ai["idei"]:
            t = str(i.get("ticker", "")).upper()
            sc = df.loc[t] if t in df.index else None
            score = ""
            if sc is not None:
                key = {"swing": "s_swing", "dividende": "s_dividend"}.get(i.get("style"), "s_long")
                score = f" · scor {stars(sc[key])}"
            L.append(f"<b>{esc(t)}</b> · {esc(i.get('style'))} · <b>{esc(i.get('action'))}</b>{score}")
            L.append(f"   intrare ~{fnum(i.get('entry'))} · țintă {fnum(i.get('target'))} · stop {fnum(i.get('stop'))}"
                     f" · max {fnum(i.get('allocation_pct'), 0)}% din portofoliu")
            L.append(f"   {esc(i.get('reason'))}")
            if i.get("risks"):
                L.append(f"   <i>Riscuri: {esc(i['risks'])}</i>")

    # Deterministic leaderboards
    L += ["", "🏆 <b>Top scoruri S&amp;P 500 (față de firmele din același sector)</b>"]
    for col, lbl in (("s_long", "Termen lung"), ("s_swing", "Swing"), ("s_dividend", "Dividende")):
        top = df[df["has_fund"]].dropna(subset=[col]).sort_values(col, ascending=False).head(5)
        L.append(f"<i>{lbl}:</i> " + ", ".join(f"{t} {v:.0f}" for t, v in top[col].items()))

    if ai.get("sentiment"):
        L += ["", "📰 <b>Sentimentul știrilor</b>"]
        for s in ai["sentiment"][:8]:
            try:
                n = int(s.get("score", 0))
            except (TypeError, ValueError):
                n = 0
            em = "🟢" if n > 0 else "🔴" if n < 0 else "⚪"
            L.append(f"{em} <b>{esc(s.get('ticker'))}</b> {esc(s.get('why'))}")
    pn = [(t, n[0]) for t in held for n in [news.get(t, [])] if n]
    if pn:
        L += ["", "🗞 <b>Știri pentru companiile tale</b>"]
        for t, n in pn:
            L.append(f'<b>{t}</b>: <a href="{esc(n["link"])}">{esc(n["title"][:110])}</a>')

    if len(movers):
        L += ["", f"📈 <b>Mișcări mari ieri (±{cfg.get('alert_move_pct', 5)}%)</b>"]
        L.append(", ".join(f"{t} {v:+.1f}%" for t, v in movers["chg_1d"].items()))

    if eightk:
        L += ["", "🗂 <b>Raportări SEC importante</b>"]
        for f in eightk[:12]:
            what = ", ".join(D.ITEM_NAMES.get(c, c) for c in f.get("items", []) if c != "9.01") or "eveniment"
            L.append(f'<b>{f["ticker"]}</b> 8-K: {esc(what)} · <a href="{esc(f["url"])}">vezi</a>')
    periodic = [f for f in filings if f["form"] in ("10-K", "10-Q", "20-F") and (f["ticker"] in held or f["ticker"] in news)]
    for f in periodic[:6]:
        L.append(f'<b>{f["ticker"]}</b> {f["form"]} (raport {"anual" if f["form"] != "10-Q" else "trimestrial"}) · '
                 f'<a href="{esc(f["url"])}">vezi</a>')

    if buys or big_sells:
        L += ["", "🕵️ <b>Insideri</b>"]
        for t, b in sorted(buys.items(), key=lambda x: -x[1]["value"])[:6]:
            L.append(f"🟢 <b>{t}</b> cumpărări {fnum(b['value'], 0)} $ · {esc(', '.join(sorted(b['people']))[:120])}")
        for s in big_sells[:5]:
            plan = " (vânzare planificată 10b5-1)" if s["planned"] else ""
            L.append(f"🔴 <b>{s['ticker']}</b> {esc(s['owner'])} a vândut {fnum(s['value'], 0)} ${plan}")

    if cal:
        L += ["", "📅 <b>Rezultate în următoarele 7 zile</b>"]
        for c in cal:
            mine = " ⭐" if c["ticker"] in held else ""
            L.append(f"{c['date'][8:]}.{c['date'][5:7]} <b>{c['ticker']}</b>{mine} {c['time']}")

    if ai.get("atentie"):
        L += ["", "👀 <b>De urmărit azi</b>"] + [f"• {esc(a)}" for a in ai["atentie"]]

    L += ["", "📒 <b>Jurnalul recomandărilor</b>"]
    if jstats:
        L.append(f"Din {jstats['since']}: {jstats['n']} recomandări urmărite, {jstats['open']} deschise · "
                 f"{jstats['win_rate']:.0f}% pe plus · medie {jstats['avg_ret']:+.1f}% "
                 f"({jstats['avg_excess']:+.1f}% față de S&amp;P 500) · cea mai bună {jstats['best']}, "
                 f"cea mai slabă {jstats['worst']}")
    else:
        L.append("Începe de azi. Peste câteva săptămâni vezi aici dacă semnalele chiar funcționează.")

    tax = cfg.get("tax", {})
    L += ["", "💱 <b>Curs și taxe</b>"]
    if fx.get("rate"):
        L.append(f"1 USD = {fx['rate']:.4f} lei ({fx['source']}, {fx['date']})")
    if ph.get("realized_usd"):
        L.append(f"Câștig realizat în {ph['realized_year']}: {fnum(ph['realized_usd'], 0, sign=True)} $ → impozit ~"
                 f"{fnum(ph['realized_tax_usd'], 0)} $ ({tax.get('capital_gains_pct', 16)}%), de declarat în "
                 f"declarația unică până la 25 mai {int(ph['realized_year']) + 1}.")
    L.append(f"Dacă ai vinde tot azi: impozit estimat {fnum(ph['tax_if_sold_all_usd'], 0)} $ "
             f"({tax.get('capital_gains_pct', 16)}% din câștig).")
    if ph["div_income_usd"]:
        L.append(f"Dividende estimate pe an: {fnum(ph['div_income_usd'], 0)} $; SUA reține "
                 f"{tax.get('us_withholding_pct', 10)}% (cu W-8BEN), în România mai plătești ~"
                 f"{fnum(ph['div_tax_ro_extra_usd'], 0)} $. Plus CASS {tax.get('cass_pct', 10)}% dacă treci de 6 salarii minime.")
    if errors:
        L += ["", "<i>Note tehnice: " + esc("; ".join(errors)) + "</i>"]
    L += ["", "<i>Analiză automată, nu consultanță financiară. Verifică înainte să tranzacționezi.</i>"]
    return "\n".join(L)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        tb = traceback.format_exc()
        log(tb)
        telegram.send("⚠️ <b>Agentul de bursă a dat eroare azi</b>\n<pre>" + esc(tb[-1500:]) + "</pre>")
        sys.exit(1)
