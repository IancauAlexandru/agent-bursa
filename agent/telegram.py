"""Send HTML messages to Telegram, split under the 4096-character limit."""
import os
import re
import time

from .common import _session, log, settings

LIMIT = 3900


def _chunks(html):
    out, cur = [], ""
    for block in html.split("\n"):
        if len(cur) + len(block) + 1 > LIMIT and cur:
            out.append(cur)
            cur = ""
        while len(block) > LIMIT:  # extremely long line: hard split on a space
            cut = block.rfind(" ", 0, LIMIT)
            cut = cut if cut > 0 else LIMIT
            out.append(block[:cut])
            block = block[cut:]
        cur += block + "\n"
    if cur.strip():
        out.append(cur)
    return out


def send(html, silent=False):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or str(settings().get("telegram_chat_id", "")).strip()
    if not token or not chat:
        log("Telegram not configured; message follows:\n" + html)
        return False
    ok = True
    for part in _chunks(html):
        payload = {"chat_id": chat, "text": part, "parse_mode": "HTML",
                   "disable_web_page_preview": True, "disable_notification": silent}
        r = _session.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=30)
        if r.status_code != 200:
            log("Telegram HTML rejected, sending as plain text:", r.text[:200])
            payload.pop("parse_mode")
            payload["text"] = re.sub(r"<[^>]+>", "", part).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
            r = _session.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=30)
            ok = ok and r.status_code == 200
            if r.status_code != 200:
                log("Telegram send failed:", r.text[:300])
        time.sleep(0.5)
    return ok
