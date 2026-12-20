"""Shared helpers: HTTP, config/state files, time, HTML escaping."""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
STATE = ROOT / "state"
STATE.mkdir(exist_ok=True)

TZ_RO = ZoneInfo("Europe/Bucharest")
TZ_NY = ZoneInfo("America/New_York")

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
# SEC asks automated clients for a descriptive User-Agent with a contact address.
_ua = os.environ.get("SEC_USER_AGENT", "").strip()
# Only use it if it looks like "Name email@domain" (never send anything token-like to SEC).
_ok = bool(re.fullmatch(r"[^@\s][^@]*\s+[\w.+-]+@[\w-]+(\.[\w-]+)+", _ua)) and len(_ua) < 120
SEC_UA = _ua if _ok else "AgentBursa personal-research agentbursa@users.noreply.github.com"
SEC_UA_SOURCE = "secret" if _ok else ("secret ignorat (nu arată ca 'Nume email')" if _ua else "implicit")

_session = requests.Session()
_last_sec_call = [0.0]


def secrets_status():
    """Log which keys reached the run (never their values)."""
    for k in ("TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "SEC_USER_AGENT"):
        v = os.environ.get(k, "").strip()
        print(f"{k}: {'setat (' + str(len(v)) + ' caractere)' if v else 'LIPSEȘTE'}", flush=True)
    print("SEC User-Agent:", SEC_UA_SOURCE, flush=True)


def log(*args):
    print(datetime.now(TZ_RO).strftime("%H:%M:%S"), *args, flush=True)


def http_get(url, sec=False, timeout=25, retries=2, **kw):
    """GET with retries. SEC calls are throttled to stay under 10 requests/second."""
    headers = kw.pop("headers", {})
    headers.setdefault("User-Agent", SEC_UA if sec else BROWSER_UA)
    headers.setdefault("Accept", "*/*")
    last = None
    for attempt in range(retries + 1):
        if sec:
            wait = 0.12 - (time.time() - _last_sec_call[0])
            if wait > 0:
                time.sleep(wait)
            _last_sec_call[0] = time.time()
        try:
            r = _session.get(url, headers=headers, timeout=timeout, **kw)
            if r.status_code == 404:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                time.sleep(2 * (attempt + 1))
                continue
            return r
        except requests.RequestException as e:
            last = str(e)
            time.sleep(2 * (attempt + 1))
    log("GET failed", url, last)
    return None


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, default=str)
    tmp.replace(path)


def settings():
    return load_json(CONFIG / "settings.json", {})


def portfolio():
    return load_json(CONFIG / "portfolio.json", {"positions": []})


def esc(s):
    return (str("" if s is None else s)
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def fnum(v, digits=2, pct=False, sign=False):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "–"
    if x != x:  # NaN
        return "–"
    s = f"{x:+,.{digits}f}" if sign else f"{x:,.{digits}f}"
    return s + ("%" if pct else "")


def yf_symbol(ticker):
    """S&P lists use BRK.B, Yahoo uses BRK-B."""
    return ticker.replace(".", "-").upper()
