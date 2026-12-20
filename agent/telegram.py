"""Send HTML messages to Telegram, split under the 4096-character limit."""
import os
import re
import time

from .common import STATE, _session, load_json, log, save_json, settings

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


CHAT_FILE = STATE / "telegram_chat.json"


def _discover_chat(token):
    """Find the chat id from the newest message sent to the bot (after the user presses /start)."""
    try:
        r = _session.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
    except Exception:  # noqa: BLE001
        return ""
    for upd in reversed(r.get("result", [])):
        msg = upd.get("message") or upd.get("my_chat_member") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat and (msg.get("chat") or {}).get("type") == "private":
            save_json(CHAT_FILE, {"chat_id": str(chat)})
            log("Telegram chat discovered from bot updates")
            return str(chat)
    return ""


def _chat_id():
    return (os.environ.get("TELEGRAM_CHAT_ID", "").strip()
            or str((load_json(CHAT_FILE, {}) or {}).get("chat_id", "")).strip()
            or str(settings().get("telegram_chat_id", "")).strip())


def send(html, silent=False):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = _chat_id()
    if token and not chat:
        chat = _discover_chat(token)
    if not token or not chat:
        log("Telegram not configured; message follows:\n" + html)
        return False
    probe = _session.post(f"https://api.telegram.org/bot{token}/getChat", json={"chat_id": chat}, timeout=20)
    if probe.status_code != 200:
        found = _discover_chat(token)
        if found:
            chat = found
        else:
            log("Telegram: chat not found. Open the bot in Telegram and press Start, then run again.")
            log("Message follows:\n" + html)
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
