"""Intraday alerts while the US market is open: ±5% moves, new 8-K filings, insider trades,
and AI summaries of quarterly results for the companies you own or follow.

Runs every 30 minutes from GitHub Actions. Each alert is sent once (state/alerts_sent.json).
"""
import re
import sys
import traceback
from datetime import datetime, timedelta

from agent import analysis as A
from agent import data as D
from agent import llm, telegram
from agent.common import STATE, TZ_NY, esc, fnum, http_get, load_json, log, portfolio, save_json, settings

SENT = STATE / "alerts_sent.json"


def market_open():
    now = datetime.now(TZ_NY)
    if now.weekday() >= 5:
        return False
    m = now.hour * 60 + now.minute
    return 9 * 60 + 25 <= m <= 16 * 60 + 20


def watch_list(pf, cfg):
    held = [p["ticker"].upper() for p in pf.get("positions", [])]
    ideas = [r["ticker"] for r in A.journal_load() if r.get("status") == "deschisă" and r.get("action") == "CUMPĂRĂ"]
    return held, list(dict.fromkeys(held + [t.upper() for t in cfg.get("extra_watchlist", [])] + ideas))


def current_filings(form):
    """EDGAR 'latest filings' Atom feed -> list of (cik, accession, link, title, role)."""
    url = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type={form}&company=&dateb=&owner=include"
           f"&start=0&count=100&output=atom")
    r = http_get(url, sec=True)
    if r is None or not r.ok:
        return []
    out = []
    for entry in re.findall(r"<entry>(.*?)</entry>", r.text, re.S):
        title = re.search(r"<title>(.*?)</title>", entry, re.S)
        link = re.search(r'<link[^>]*href="([^"]+)"', entry)
        acc = re.search(r"accession-number=(\d{10}-\d{2}-\d{6})", entry) or re.search(r"(\d{10}-\d{2}-\d{6})", entry)
        cik = re.search(r"\((\d{10})\)", title.group(1) if title else "")
        role = re.search(r"\((Issuer|Reporting|Filer|Subject)\)", title.group(1) if title else "")
        if title and link and acc and cik:
            out.append({"cik": int(cik.group(1)), "accession": acc.group(1), "link": link.group(1),
                        "title": title.group(1), "role": role.group(1) if role else "", "form": form})
    return out


def main():
    if not market_open() and "--force" not in sys.argv:
        log("US market closed: nothing to do")
        return
    cfg, pf = settings(), portfolio()
    held, watch = watch_list(pf, cfg)
    today = datetime.now(TZ_NY).date().isoformat()
    sent = load_json(SENT, {})
    cutoff = (datetime.now(TZ_NY) - timedelta(days=10)).date().isoformat()
    sent = {k: v for k, v in sent.items() if v >= cutoff}
    msgs = []

    def once(key, text):
        if key not in sent:
            sent[key] = today
            msgs.append(text)

    # 1. Price moves vs previous close
    prices = D.download_prices(watch, period="5d", interval="1d")
    lim = cfg.get("alert_move_pct", 5)
    for t, d in prices.items():
        if len(d) < 2:
            continue
        last, prev = float(d["Close"].iloc[-1]), float(d["Close"].iloc[-2])
        chg = (last / prev - 1) * 100
        if abs(chg) >= lim:
            direction = "up" if chg > 0 else "down"
            mine = "⭐ în portofoliu" if t in held else "din ideile tale"
            once(f"move:{t}:{today}:{direction}",
                 f"{'🚀' if chg > 0 else '⚠️'} <b>{t} {chg:+.1f}%</b> azi, la {fnum(last)} $ ({mine})")

    # 2. New SEC filings (8-K, Form 4) for watched companies
    tmap = D.sec_ticker_map()
    ciks = {tmap[t.replace(".", "-")]: t for t in watch if t.replace(".", "-") in tmap}
    for f in current_filings("8-K"):
        t = ciks.get(f["cik"])
        if not t or f"8k:{f['accession']}" in sent:
            continue
        codes = D.item_codes(D.eightk_items(f["cik"], f["accession"]))
        what = ", ".join(D.ITEM_NAMES.get(c, c) for c in codes if c != "9.01") or "eveniment"
        text = f'🗂 <b>{t}</b> a depus un 8-K: {esc(what)} · <a href="{esc(f["link"])}">vezi</a>'
        if "2.02" in codes and t in held:
            pr = D.press_release_text(f["cik"], f["accession"])
            s = llm.ask_json("Ești analist financiar. Răspunzi în română, concis, doar JSON.",
                             "Rezumă comunicatul de rezultate pentru un investitor care deține acțiunea. JSON: "
                             "{\"cifre\": [str] (venituri, EPS, marje, ghidaj vs anul trecut și vs estimări dacă apar), "
                             "\"ce_s_a_schimbat\": str, \"ton_conducere\": str, \"verdict\": str}\n\n" + pr, 2048) if pr else None
            if s:
                text = (f"🧾 <b>Rezultate {t}</b>\n" + "\n".join(f"• {esc(c)}" for c in s.get("cifre", [])[:6])
                        + f"\n<i>Ce s-a schimbat:</i> {esc(s.get('ce_s_a_schimbat', ''))}"
                        + f"\n<i>Tonul conducerii:</i> {esc(s.get('ton_conducere', ''))}"
                        + f"\n<i>Concluzie:</i> {esc(s.get('verdict', ''))}"
                        + f'\n<a href="{esc(f["link"])}">Raportarea SEC</a>')
        once(f"8k:{f['accession']}", text)

    for f in current_filings("4"):
        t = ciks.get(f["cik"])
        if not t or f["role"] not in ("Issuer", "") or f"f4:{f['accession']}" in sent:
            continue
        folder = D.filing_folder(f["cik"], f["accession"])
        r = http_get(f"{folder}/{f['accession']}.txt", sec=True)
        p = D.parse_form4(r.text) if r is not None and r.ok else None
        if not p:
            continue
        for tx in p["tx"]:
            if tx["code"] == "P" or tx["value"] >= cfg.get("big_insider_sale_usd", 1e6):
                kind = "a CUMPĂRAT" if tx["code"] == "P" else "a vândut"
                plan = " (vânzare planificată 10b5-1)" if tx["planned"] and tx["code"] == "S" else ""
                once(f"f4:{f['accession']}",
                     f"{'🟢' if tx['code'] == 'P' else '🔴'} <b>{t}</b>: {esc(p['owner'].title())}"
                     f"{' (' + esc(p['title']) + ')' if p['title'] else ''} {kind} {fnum(tx['shares'], 0)} acțiuni "
                     f"la {fnum(tx['price'])} $ = {fnum(tx['value'], 0)} ${plan}")
                break
        sent.setdefault(f"f4:{f['accession']}", today)

    if msgs:
        telegram.send("🔔 <b>Alertă bursă</b>\n\n" + "\n\n".join(msgs))
    save_json(SENT, sent)
    log(f"Alerts sent: {len(msgs)}")


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        log(traceback.format_exc())
        sys.exit(1)
